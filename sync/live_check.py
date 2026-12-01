"""Checks every assistant function once with the REAL model and prints PASS/FAIL with a short sample.

    python3 live_check.py          (about 12 model calls, roughly 10 to 20 cents)
    python3 live_check.py --fake   (same steps with a canned model, free, proves the script itself)
Uses golden cases c001 and c002 in a private copy. Your real mailbox is not touched and nothing is sent.
"""
import difflib, json, sys, time
import db, drafting
import real_check as R

RESULTS = []


def check(name, fn):
    """Run one named check, print pass or fail with timing, and return the result."""
    t0 = time.time()
    try:
        ok, sample = fn()
    except Exception as ex:
        ok, sample = False, f"{type(ex).__name__}: {str(ex)[:300]}"
    RESULTS.append((name, ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  ({time.time() - t0:.0f}s)\n      {str(sample)[:420]}".replace("\n", "\n"), flush=True)


def edits_between(a, b):
    """Word-level differences between two texts, as (tag, before, after) tuples."""
    x, y = a.split(), b.split()
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, x, y).get_opcodes():
        if tag != "equal":
            out.append({"n": len(out) + 1, "old": " ".join(x[i1:i2]), "new": " ".join(y[j1:j2])})
    return out


def setup(cid, fake, cases, path):
    """Prepare a database, context and thread for a golden case."""
    import golden_context as g, load_enron, models as M
    case = cases[cid]
    con = g.copy_db(path); g.apply_case(con, case)
    inc = case["incoming"]; me = R.my_addresses(case) or ["me@example.com"]; tid = "gmail:live-" + cid
    db.add_email(con, "gmail", "live-" + cid, load_enron.to_iso(inc["date"]), inc["from"], to=me, subject=inc.get("subject", ""),
                 body=inc.get("body", ""), thread_id=tid, sender_name=inc.get("from_name"))
    con.commit()
    models = R.fake_models(con) if fake else M.real_models(con)
    ctx = drafting.Ctx(models, me, retriever_factory=lambda a: drafting.make_retriever(con, a, models))
    return con, ctx, tid, case


def main():
    """Run the live checks against the real or fake models."""
    fake = "--fake" in sys.argv
    cases = {c["id"]: c for c in map(json.loads, open(R.find("eval", "data", "golden_set.jsonl")))}
    path = R.eval_db()
    con, ctx, tid, case = setup("c001", fake, cases, path)
    S = {}

    def t_draft():
        r = drafting.write_reply(con, ctx, tid); S["d1"] = r
        return len(r["body"].split()) > 5, f"{r['body'][:200]} | cost ${r['cost_usd']:.3f}, calls {r['calls']}, searches {len(r['searches'])}"
    check("1. Write a draft", t_draft)

    def t_crit():
        r = drafting.critique_draft(con, ctx, S["d1"]["draft_id"])
        return bool(r["summary"]), f"{r['summary']} || more: {r['detail'][:150]}"
    check("2. Feedback line on the draft", t_crit)

    def t_revise():
        r = drafting.revise(con, ctx, S["d1"]["draft_id"], "Make it shorter.")
        S["d2"] = r; a, b = S["d1"]["body"], r["body"]
        return r["body"].strip() != a.strip() and len(b.split()) <= len(a.split()), f"{len(a.split())} -> {len(b.split())} words: {b[:200]}"
    check("3. Ask for a change (shorter)", t_revise)

    def t_explain():
        ed = edits_between(S["d1"]["body"], S["d2"]["body"])[:6]; S["ed"] = ed
        r = drafting.explain_edits(con, ctx, S["d2"]["draft_id"], ed)
        return len(r["edits"]) >= 1, json.dumps(r["edits"][:3])
    check("4. Rate and explain the edits", t_explain)

    def t_disc():
        r = drafting.discuss_edit(con, ctx, S["d2"]["draft_id"], S["ed"][0], "Why did you make this change?")
        return bool(r["answer"]), f"{r['answer'][:200]} | suggestion: {r.get('replacement')}"
    check("5. Discuss one edit (why)", t_disc)

    def t_disc_own():
        mine = "Happy to send it by Friday."
        r = drafting.discuss_edit(con, ctx, S["d2"]["draft_id"], S["ed"][0], f"Use exactly this wording: {mine}")
        return (r.get("replacement") or "").strip() == mine, f"asked: {mine!r} | replacement: {r.get('replacement')!r} | comment: {r['answer'][:150]}"
    check("6. Discuss: your own wording is kept as written", t_disc_own)

    def t_ask():
        n0 = len(db.list_drafts(con, db.session_for_thread(con, db.contact_id_for(con, case['contact']), tid)))
        r = drafting.ask(con, ctx, tid, "Did I answer everything they asked?")
        n1 = len(db.list_drafts(con, db.session_for_thread(con, db.contact_id_for(con, case['contact']), tid)))
        txt = r.get("answer") or r.get("text") or json.dumps(r)
        return n0 == n1 and len(txt) > 20, f"drafts before/after {n0}/{n1}: {txt[:250]}"
    check("7. Ask a question (answer in text, no new draft)", t_ask)

    con2, ctx2, tid2, case2 = setup("c002", fake, cases, path)

    def t_own():
        r = drafting.write_own(con2, ctx2, tid2, "Jason,\n\nI got it but cannot open it. Can you resend?\n\nVince")
        return r["body"].startswith("Jason"), f"your text kept; critic proposed {len(r['pending_edits'])} edits; cost ${r['cost_usd']:.3f}"
    check("8. You write your own reply, the assistant reviews it", t_own)

    def t_search():
        retrieve = drafting.make_retriever(con, case["contact"], ctx.models)
        ids = retrieve("presentation abstract San Antonio INFORMS seminar", "2000-09-29T10:17:00")
        subj = [con.execute("select sent_at,subject from emails where id=?", (i,)).fetchone() for i in ids[:3]]
        return len(ids) > 0, f"{len(ids)} hits; top: " + "; ".join(f"{s['sent_at'][:10]} {s['subject'][:40]}" for s in subj)
    check("9. Search finds this contact's older emails", t_search)

    print("\n" + "=" * 60)
    bad = [n for n, ok in RESULTS if not ok]
    print(f"{len(RESULTS) - len(bad)} of {len(RESULTS)} passed." + ("" if not bad else "  FAILED: " + "; ".join(bad)))


if __name__ == "__main__":
    main()
