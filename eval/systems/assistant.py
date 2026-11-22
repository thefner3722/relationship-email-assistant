"""The relationship email assistant (the sync/ folder) as harness systems.

  assistant           the app's own drafting pipeline with the M2 prompt (the email only): context assembly with per-source budgets,
                      keyword + meaning search of the contact's emails before the case date, the search tool (max 3 per draft); no critic
  assistant_rerank    the same, with the model re-ranking the search results (the M3 ablation: re-rank on vs off)
  assistant_nosearch  the same, but no past emails at all: no search, no search tool (shows what search is worth)
  assistant_check     the same as assistant, but the M3 prompt: CHECK list, email and rationale in the one call (the sections in cache order)
  assistant_nocheck   the same as assistant_check, but without the CHECK list
  assistant_m2rule    the same as assistant, plus one narrow rule against new promises by the user (M4)
  assistant_m2ask     the same as assistant_m2rule, plus the rule to ask the sender when a fact is missing (M4, to-do item 1f)
  assistant_m2steps   the same as assistant, plus one ordered five-line block on commitments, questions and style (M4, v3)
  assistant_m2v4      the same as assistant_m2ask (v2) with three edits: needed fact, the exception on next steps, align with style (M4, v4)
  assistant_m2v5      the same as v4, but the rule replaces the old line "If you lack a fact, say so plainly..." in the fact rules (M4, v5)
  assistant_m2v6      the same as v5, but the line that called past emails "background" now tells the model to check them first (M4, v6)
  assistant_m2v7      the same as v6, plus one sentence: keep references to the history in line with the style (M4, v7)
  assistant_m2v8      the same as v6, with the commitments rule replaced: which commitments count and what to do for each (M4, v8)
  assistant_m2v9      the same as v6, with a shorter commitments rule: keep yours, follow up on theirs, include new ones (M4, v9)
  assistant_m2v10     the same as v9, plus one fact rule: do not state the user's own situation or decisions, or tentative things as settled (M4, v10)
  assistant_m2v11     the same as v9, plus a softer fact rule: every factual claim must be supported by the context or the incoming email (M4, v11)
  assistant_m2v12     the same as v11, with the fact rule shortened to one sentence (M4, v12)
  assistant_m2v13     the same as v9, plus one fact rule: claims must be supported, and still address commitments, context, style, objectives (M4, v13)
  assistant_m2v14     the same as v11, with the current email chain added to the priority list at place 3 (M4, v14; item 1c)
  assistant_m2v15     the same as v11, with commitments above past emails in the priority list and in the section order (M4, v15)
  assistant_m2v16     the same as v11, plus one last line: check the draft against the contact rules, the style and the length limit (M4, v16; item 1b)
  assistant_m2v17     the same as v11, plus one sentence in the commitments rule: answer what this sender is still waiting for (M4, v17)
  assistant_m2v18     the same as v17, plus one rule: a fact only the user has becomes a blank in square brackets to fill in (M4, v18)
  assistant_m2v11_split  the same as v11, with query splitting on and no re-rank (M4; item 2d)
  assistant_m2v11r     the same as v11, and the rationale is written in the same call (M4; item 1e)
  assistant_m2v11_rerank the same as v11, with re-rank on the top 100; ASSISTANT_SPLIT=1 adds query splitting (M4)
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


def _run_pinned(case, *, rerank=False, search_on=True, models_factory=None, critic=False, split_only=False):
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
                                                                    split=(split and rerank) or split_only, rerank_role="rerank_small")   # split_only: query splitting without re-rank (item 2d)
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


def _run(case, *, rerank=False, search_on=True, models_factory=None, critic=False, split_only=False):
    """Runs one case. When no prompt version is asked for, this is the Milestone 3 prompt ("m2", called v0 in the report): the app's own
    default became v11 in M4, and the "assistant" system must keep producing the Milestone 3 behaviour so its results can be rerun."""
    pin = "ASSISTANT_PROMPT" not in os.environ
    if pin:
        os.environ["ASSISTANT_PROMPT"] = "m2"
    try:
        return _run_pinned(case, rerank=rerank, search_on=search_on, models_factory=models_factory, critic=critic, split_only=split_only)
    finally:
        if pin:
            os.environ.pop("ASSISTANT_PROMPT", None)


def _with_prompt(version, case, models_factory=None, **run_kw):
    """Run one case with the drafting prompt `version` ("check", "nocheck"); the default is the M2 prompt. The harness runs one case at a time."""
    os.environ["ASSISTANT_PROMPT"] = version
    try:
        return _run(case, models_factory=models_factory, **run_kw)
    finally:
        os.environ.pop("ASSISTANT_PROMPT", None)


def draft_check(case, models_factory=None):
    """The M3 prompt: a CHECK list, then the email, then the rationale, all in the one drafting call (no critic)."""
    return _with_prompt("check", case, models_factory)


def draft_nocheck(case, models_factory=None):
    """The M3 prompt without the CHECK list: the email, then the rationale. Extra comparison: what the CHECK list does."""
    return _with_prompt("nocheck", case, models_factory)


def draft_m2rule(case, models_factory=None):
    """The M2 prompt plus the narrow new-promise rule (assemble.NEW_PROMISE_RULE). M4 test: does hard test 4 improve without the judge score falling?"""
    return _with_prompt("m2rule", case, models_factory)


def draft_m2ask(case, models_factory=None):
    """assistant_m2rule plus the ask-the-sender rule (assemble.ASK_SENDER_RULE), to-do item 1f. M4 test: does the judge score for
    "accounts for context" recover while the hard tests hold?"""
    return _with_prompt("m2ask", case, models_factory)


def draft_m2steps(case, models_factory=None):
    """v3: the M2 prompt plus the ordered block assemble.STEPS_RULE (answer or decide first, keep existing promises, no new promises,
    ask one question only when a fact is missing, match the owner's tone and length)."""
    return _with_prompt("m2steps", case, models_factory)


def draft_m2v4(case, models_factory=None):
    """v4: the M2 prompt plus assemble.V4_RULE (v2 with three edits: "needed fact", the exception on next steps, "aligns with style")."""
    return _with_prompt("m2v4", case, models_factory)


def draft_m2v5(case, models_factory=None):
    """v5: the M2 prompt with its last fact rule ("If you lack a fact, say so plainly...") replaced by assemble.V5_RULE."""
    return _with_prompt("m2v5", case, models_factory)


def draft_m2v6(case, models_factory=None):
    """v6: v5 with the "past emails are background" line replaced by assemble.USE_HISTORY_LINE (check the history before writing)."""
    return _with_prompt("m2v6", case, models_factory)


def draft_m2v7(case, models_factory=None):
    """v7: v6 plus assemble.HISTORY_STYLE_NOTE (references to the history stay in line with the style)."""
    return _with_prompt("m2v7", case, models_factory)


def draft_m2v8(case, models_factory=None):
    """v8: v6 with the commitments rule replaced by assemble.COMMITMENT_RULE (which commitments count, what to do for each direction)."""
    return _with_prompt("m2v8", case, models_factory)


def draft_m2v9(case, models_factory=None):
    """v9: v6 with the commitments rule replaced by assemble.COMMITMENT_RULE_V9 (keep yours, follow up on theirs, include new ones)."""
    return _with_prompt("m2v9", case, models_factory)


def draft_m2v10(case, models_factory=None):
    """v10: v9 plus assemble.OWN_SITUATION_RULE (no statements about the user's own situation or decisions; nothing tentative as settled)."""
    return _with_prompt("m2v10", case, models_factory)


def draft_m2v11(case, models_factory=None):
    """v11: v9 plus assemble.SUPPORTED_CLAIM_RULE (every factual claim, including about the user's own situation, must be supported)."""
    return _with_prompt("m2v11", case, models_factory)


def draft_m2v12(case, models_factory=None):
    """v12: v9 plus assemble.SUPPORTED_CLAIM_RULE_V12 (the v11 rule without the emphasis sentence and without the word "factual")."""
    return _with_prompt("m2v12", case, models_factory)


def draft_m2v13(case, models_factory=None):
    """v13: v9 plus assemble.SUPPORTED_CLAIM_RULE_V13 (claims must be supported, and the reply still addresses commitments, context, style and objectives)."""
    return _with_prompt("m2v13", case, models_factory)


def draft_m2v14(case, models_factory=None):
    """v14: v11 with the email being answered and its thread at place 3 of the priority list (assemble.PRECEDENCE_V14; item 1c)."""
    return _with_prompt("m2v14", case, models_factory)


def draft_m2v15(case, models_factory=None):
    """v15: v11 with commitments above past emails, in the priority list (assemble.PRECEDENCE_V15) and in the section order."""
    return _with_prompt("m2v15", case, models_factory)


def draft_m2v16(case, models_factory=None):
    """v16: v11 plus assemble.STYLE_CHECK_LINE (check the finished draft against the contact rules, the style and the length limit)."""
    return _with_prompt("m2v16", case, models_factory)


def draft_m2v17(case, models_factory=None):
    """v17: v11 plus assemble.WAITING_ANSWER_LINE (answer what this sender is still waiting for, in one short sentence, when supported)."""
    return _with_prompt("m2v17", case, models_factory)


def draft_m2v11_split(case, models_factory=None):
    """v11 with query splitting switched on and no re-rank (to-do item 2d: test query splitting end to end). One call to the small
    model turns the incoming email into up to 4 short searches; their results are merged. In the M3 search test splitting alone
    raised the needed emails found from 65% to 82%; this system shows whether the drafts get better."""
    return _with_prompt("m2v11", case, models_factory, split_only=True)


def draft_m2v11_rerank(case, models_factory=None):
    """v11 with re-rank on the top 100 (set ASSISTANT_SPLIT=1 to add query splitting, as the app's --rerank does). Why: the M3 test of
    re-rank used the v0 prompt, which called past emails "background"; v11 tells the model to check the history first, so better
    search results might now reach the draft. Re-rank only runs for contacts whose history does not fit in the prompt."""
    return _with_prompt("m2v11", case, models_factory, rerank=True)


def draft_m2v11r(case, models_factory=None):
    """v11 that also writes the rationale in the same call (assemble.SYSTEM_M2V11R; to-do item 1e)."""
    return _with_prompt("m2v11r", case, models_factory)


def draft_m2v18(case, models_factory=None):
    """v18: v17 plus assemble.USER_BLANK_LINE (a fact only the user has becomes a blank in square brackets for the user to fill in)."""
    return _with_prompt("m2v18", case, models_factory)
