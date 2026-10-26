"""The relationship email assistant (the sync/ folder) as harness systems.

  assistant           the app's own drafting pipeline with the M2 prompt (the email only): context assembly with per-source budgets,
                      keyword + meaning search of the contact's emails before the case date, the search tool (max 3 per draft); no critic
  assistant_rerank    the same, with the model re-ranking the search results (the M3 ablation: re-rank on vs off)
  assistant_nosearch  the same, but no past emails at all: no search, no search tool (shows what search is worth)
  assistant_check     the same as assistant, but the M3 prompt: CHECK list, email and rationale in the one call (the sections in cache order)
  assistant_nocheck   the same as assistant_check, but without the CHECK list
  assistant_critic    the same as assistant, but with the separate critic call on every fresh draft (the old setup, for reference)

Every case runs in its own private in-memory copy of enron_eval.db, filled with that case's rules, memory facts and
commitments (golden_context.py), and the incoming email is added as the newest email of a one-email thread.
The model is called at GEN_TEMPERATURE (0 by default), like the baselines, so runs are repeatable and comparable.
"""
import os
import sys
import time
from pathlib import Path

import config
import providers

HERE = Path(__file__).resolve().parent
SYNC = Path(os.environ.get("ASSISTANT_SYNC_DIR") or HERE.parents[1] / "sync")
_BASE = {}


def _modules():
    if str(SYNC) not in sys.path:
        sys.path.insert(0, str(SYNC))
    import db, drafting, golden_context, load_enron, models, search, build_eval_db     # noqa: F401
    return db, drafting, golden_context, load_enron, models, search, build_eval_db


def _embedder():
    """(embed function, model name) or (None, None) when there is no OpenAI key: then search is keyword only."""
    if os.environ.get("ASSISTANT_NO_EMBED"):
        return None, None
    model = os.environ.get("EMBED_MODEL", "text-embedding-3-small")
    try:
        from openai import OpenAI
        client = OpenAI(api_key=config.OPENAI_API_KEY or None)

        def embed(texts):
            r = client.embeddings.create(model=model, input=texts)
            embed.last_tokens = r.usage.total_tokens
            return [d.embedding for d in r.data]
        return embed, model
    except Exception:
        return None, None


def base_db():
    """The shared evaluation database (Enron emails, 67 contacts), built once, with every email embedded once."""
    if "path" in _BASE:
        return _BASE["path"]
    db, drafting, g, load_enron, models, search, build = _modules()
    path = Path(os.environ.get("ASSISTANT_EVAL_DB") or SYNC / "enron_eval.db")
    if not path.exists():
        proc = HERE.parent / "data" / "processed"
        print("Building enron_eval.db (one time)…", file=sys.stderr)
        build.build(str(proc / "messages.jsonl"), str(proc / "contacts.jsonl"), str(path))
    embed, model = _embedder()
    if embed:
        con = db.connect(str(path))
        n = search.embed_missing(con, con.execute("SELECT * FROM emails").fetchall(), embed, model)
        if n:
            print(f"Embedded {n} emails (one time).", file=sys.stderr)
        con.close()
    _BASE["path"], _BASE["embed"], _BASE["model"] = str(path), embed, model
    return _BASE["path"]


def _roles(con):
    """The four model roles, all through providers.call_model (so the spend counter sees them), at GEN_TEMPERATURE."""
    db, drafting, g, load_enron, models, search, build = _modules()

    def role(max_tokens):
        def call(system, user):
            r = providers.call_model(config.GEN_PROVIDER, config.GEN_MODEL, system + "\n\n" + user, max_tokens=max_tokens,
                                     temperature=config.GEN_TEMPERATURE, reasoning_effort=config.GEN_REASONING_EFFORT)
            usd = 0.0
            try:
                pi, po = config.price_for(r["model"], r["backend"])
                usd = (r["prompt_tokens"] * pi + r["completion_tokens"] * po) / 1e6
            except KeyError:
                pass
            return {"text": r["text"], "prompt_tokens": r["prompt_tokens"], "completion_tokens": r["completion_tokens"], "usd": usd}
        return {"name": config.GEN_MODEL, "call": call}
    small = os.environ.get("RERANK_SMALL_MODEL", "gpt-6-luna")        # the cheap model that re-ranks and splits
    config.PRICES.setdefault(small, (0.10, 0.50))

    def cheap(system, user):
        r = providers.call_model("openai", small, system + "\n\n" + user, max_tokens=1500, temperature=1)       # the cheap model rejects temperature 0 (400 error), so it runs at its default, as in the app
        pi, po = config.price_for(r["model"], r["backend"])
        return {"text": r["text"], "prompt_tokens": r["prompt_tokens"], "completion_tokens": r["completion_tokens"],
                "usd": (r["prompt_tokens"] * pi + r["completion_tokens"] * po) / 1e6}
    return models.Models(con, {"drafter": role(config.MAX_DRAFT_TOKENS), "critic": role(2000), "commitments": role(2000),
                               "rerank": role(1500), "rerank_small": {"name": small, "call": cheap}}, _BASE.get("embed"), _BASE.get("model"))


def my_addresses(case):
    """The user's own addresses: whoever sent the 'sent' emails. These senders are labelled YOU in the prompt. (An earlier version
    also added every To: address of the received mail; that made the sender of the incoming email count as YOU in cases c009,
    c016, c029 and c032, so there was nobody to answer and the draft failed.) Fallback when nothing was sent: the most common
    recipient of received mail."""
    sent = {m["from"].lower() for m in case["history"] if m.get("direction") == "sent"}
    if sent:
        return sorted(sent)
    from collections import Counter
    c = Counter(a.lower() for m in case["history"] if m.get("direction") == "received" for a in m.get("to", []))
    return [c.most_common(1)[0][0]] if c else ["me@example.com"]


def _run(case, *, rerank=False, search_on=True, models_factory=None, critic=False):
    db, drafting, g, load_enron, models, search, build = _modules()
    path = base_db()
    con = g.copy_db(path)
    g.apply_case(con, case)
    inc = case["incoming"]
    me = my_addresses(case)
    tid = "gmail:case-" + case["id"]
    db.add_email(con, "gmail", "case-" + case["id"], load_enron.to_iso(inc["date"]), inc["from"], to=me,
                 subject=inc.get("subject", ""), body=inc.get("body", ""), thread_id=tid, sender_name=inc.get("from_name"))
    con.commit()
    m = (models_factory or _roles)(con)
    kw = dict(use_search_tool=search_on, max_rounds=2 if critic else 0)
    if search_on:
        pool = int(os.environ.get("ASSISTANT_RERANK_POOL", "100")); split = os.environ.get("ASSISTANT_SPLIT") == "1"
        kw["retriever_factory"] = lambda a: drafting.make_retriever(con, a, m, rerank=rerank, rerank_pool=pool if rerank else None,
                                                                    split=split and rerank, rerank_role="rerank_small")
    ctx = drafting.Ctx(m, me, **kw)
    t0 = time.perf_counter()
    r = drafting.write_reply(con, ctx, tid)
    secs = time.perf_counter() - t0
    row = con.execute("SELECT prompt_copy FROM chat_messages WHERE id=?", (r["draft_id"],)).fetchone()
    import json
    frozen = json.loads(row["prompt_copy"])
    use = con.execute("SELECT COALESCE(SUM(input_tokens),0) i, COALESCE(SUM(output_tokens),0) o, COUNT(*) n FROM request_log "
                      "WHERE kind IN ('drafter','critic','commitments','rerank','rerank_small')").fetchone()
    return {"draft": r["body"], "prompt": frozen["system"] + "\n\n" + frozen["user"],
            "prompt_tokens": int(use["i"]), "completion_tokens": int(use["o"]), "latency_s": secs,
            "model": config.GEN_MODEL, "backend": config.GEN_PROVIDER,
            "extra": {"calls": int(use["n"]), "searches": len(r["searches"]), "rounds": r["rounds"], "quiet_edits": r["quiet_edits"],
                      "critic_failed": bool(r["critic_failed"]), "capped": bool(r["notice"]), "context_tokens": frozen.get("tokens", 0),
                      "rationale_ok": bool(frozen.get("rationale"))}}


def draft(case, models_factory=None):
    return _run(case, models_factory=models_factory)


def draft_rerank(case, models_factory=None):
    return _run(case, rerank=True, models_factory=models_factory)


def draft_nosearch(case, models_factory=None):
    return _run(case, search_on=False, models_factory=models_factory)


def draft_critic(case, models_factory=None):
    return _run(case, models_factory=models_factory, critic=True)


def _with_prompt(version, case, models_factory=None):
    """Run one case with the drafting prompt `version` ("check", "nocheck"); the default is the M2 prompt. The harness runs one case at a time."""
    os.environ["ASSISTANT_PROMPT"] = version
    try:
        return _run(case, models_factory=models_factory)
    finally:
        os.environ.pop("ASSISTANT_PROMPT", None)


def draft_check(case, models_factory=None):
    """The M3 prompt: a CHECK list, then the email, then the rationale, all in the one drafting call (no critic)."""
    return _with_prompt("check", case, models_factory)


def draft_nocheck(case, models_factory=None):
    """The M3 prompt without the CHECK list: the email, then the rationale. Extra comparison: what the CHECK list does."""
    return _with_prompt("nocheck", case, models_factory)
