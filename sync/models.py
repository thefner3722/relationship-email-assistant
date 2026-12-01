"""The models the assistant uses, one named role each, with cost counting and the request log.

Roles:  drafter (writes the reply), critic (reviews it), commitments (reads promises), rerank (orders search results).
Every call is counted (tokens, dollars, delay) and written to request_log, so the context audit and the cost report
come from the same numbers.

Models(con, roles) takes, for each role, a name and a function call(system, user) -> dict with keys
  text, prompt_tokens, completion_tokens, usd
so tests use stand-ins. real_models(con) builds the real ones from your M2 setup (eval/config.py and eval/.env).
Which model each role uses:  DRAFT_MODEL / CRITIC_MODEL / COMMIT_MODEL / RERANK_MODEL in the environment,
otherwise GEN_MODEL from eval/.env. The critic and the test-harness judge should be different prompts,
ideally different models (set CRITIC_MODEL to get that).
"""
import os, sys, time
import db

ROLES = ("drafter", "critic", "commitments", "rerank")


class Models:
    """The model roles (draft, judge, commitments, embed) and the running cost of calls made through them."""
    def __init__(self, con, roles, embed=None, embed_model=None):
        self.con, self.roles = con, roles
        self.embed, self.embed_model = embed, embed_model
        self.trace = None                    # set by drafting for one request: every model call is then also written to the step trace
        self.reset()

    def reset(self):
        """Start counting a new draft request."""
        self.spent, self.calls, self.log_ids = 0.0, 0, []

    @property
    def names(self):
        """Model name per role, for display and logging."""
        return {r: v["name"] for r, v in self.roles.items()}

    def fn(self, role):
        """call(system, user) -> text for one role. Counts cost and logs the call, also when it fails."""
        spec = self.roles[role]

        def call(system, user):
            t0 = time.time()
            err = None
            try:
                r = spec["call"](system, user)
            except Exception as ex:
                db.log_request(self.con, role, model=spec["name"], latency_ms=int((time.time() - t0) * 1000), error=str(ex)[:300])
                self.log_ids.append(self.con.execute("SELECT last_insert_rowid()").fetchone()[0])
                if self.trace:
                    self.trace.step("model_call", role=role, model=spec["name"], latency_ms=int((time.time() - t0) * 1000), error=str(ex)[:200])
                raise
            usd = float(r.get("usd") or 0.0)
            self.spent += usd; self.calls += 1
            db.log_request(self.con, role, model=spec["name"], input_tokens=r.get("prompt_tokens"),
                           output_tokens=r.get("completion_tokens"), latency_ms=int((time.time() - t0) * 1000), cost_usd=usd, error=err)
            self.log_ids.append(self.con.execute("SELECT last_insert_rowid()").fetchone()[0])
            if self.trace:
                self.trace.step("model_call", role=role, model=spec["name"], input_tokens=r.get("prompt_tokens"),
                                output_tokens=r.get("completion_tokens"), latency_ms=int((time.time() - t0) * 1000), cost_usd=round(usd, 5))
            return r["text"]
        return call

    def attach_to_message(self, message_id):
        """Link every logged call of this request to the draft it produced (for the audit totals)."""
        if self.log_ids:
            self.con.execute("UPDATE request_log SET message_id=? WHERE id IN (%s)" % ",".join("?" * len(self.log_ids)),
                             (message_id, *self.log_ids))
            self.con.commit()

    def totals(self):
        """Token and cost totals across all calls so far."""
        return {"calls": self.calls, "usd": self.spent}


def totals_for_message(con, message_id):
    """Sum of the logged calls that produced one draft. The audit headline uses this."""
    r = con.execute("SELECT COUNT(*) n, COALESCE(SUM(cost_usd),0) usd, COALESCE(SUM(input_tokens),0) tin, "
                    "COALESCE(SUM(output_tokens),0) tout FROM request_log WHERE message_id=?", (message_id,)).fetchone()
    return {"calls": r["n"], "usd": r["usd"], "tokens_in": r["tin"], "tokens_out": r["tout"]}


def real_models(con, max_tokens=3000):
    """The real models, from the M2 setup. Needs eval/config.py and eval/.env (as for run_commitments.py)."""
    import run_commitments
    sys.path.insert(0, run_commitments.eval_dir())
    import config, providers

    # The Thinking switch (M4): how much the drafter thinks before it writes. None = leave it to the provider's default (as before
    # M4). The web app sets it per request: "medium" when the switch is on, "none" when it is off. Those are the two settings measured
    # in the M4 evaluation (25 cases: medium raised all four hard tests from 48% to 60% and the judge score from 4.20 to 4.31, for
    # about 0.6 cents and 1.4 seconds more per draft). Only the drafter role uses it; the other roles are unchanged.
    thinking = {"effort": None}

    def role(env, tokens, default=None, default_price=None, thinks=False):
        model = os.environ.get(env) or (default[0] if default else config.GEN_MODEL)
        provider = os.environ.get(env.replace("_MODEL", "_PROVIDER")) or (default[1] if default else config.GEN_PROVIDER)
        if default_price and model == default[0]:
            config.PRICES.setdefault(model, default_price)       # price per million tokens (input, output) for this small model

        def call(system, user):
            r = providers.call_model(provider, model, system + "\n\n" + user, max_tokens=tokens, temperature=1,
                                     reasoning_effort=thinking["effort"] if thinks else None)
            usd = 0.0
            try:
                pi, po = config.price_for(r["model"], r["backend"])
                usd = (r["prompt_tokens"] * pi + r["completion_tokens"] * po) / 1e6
            except KeyError:
                pass
            return {"text": r["text"], "prompt_tokens": r["prompt_tokens"], "completion_tokens": r["completion_tokens"], "usd": usd}
        return {"name": model, "call": call}

    roles = {"drafter": role("DRAFT_MODEL", max_tokens, thinks=True), "critic": role("CRITIC_MODEL", 2000),
             "commitments": role("COMMIT_MODEL", 2000), "rerank": role("RERANK_MODEL", 1500),
             "rerank_small": role("RERANK_SMALL_MODEL", 1500, ("gpt-6-luna", "openai"), (0.10, 0.50))}   # the cheap re-ranker
    embed, embed_model = None, os.environ.get("EMBED_MODEL", "text-embedding-3-small")
    try:
        from openai import OpenAI
        client = OpenAI()

        def embed(texts):
            r = client.embeddings.create(model=embed_model, input=texts)
            embed.last_tokens = r.usage.total_tokens
            return [d.embedding for d in r.data]
    except Exception:
        embed = None            # no key or no openai package: keyword search only
    m = Models(con, roles, embed, embed_model)
    m.thinking = thinking
    return m
