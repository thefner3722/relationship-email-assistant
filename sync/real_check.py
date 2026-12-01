"""Run a few golden cases through the real assistant pipeline with the real model, and print what happened.

    python3 real_check.py                 # 2 cases (c001, c002)
    python3 real_check.py c010 c033       # chosen cases
    python3 real_check.py --fake          # same plumbing with a canned model: costs nothing, proves the setup

It needs enron_eval.db (built here the first time from eval/data/processed) and eval/.env (your keys).
Nothing is written to your real database (assistant.db) and nothing is sent anywhere.
"""
import json, os, sys, time
import db, golden_context as g, drafting, models as M, build_eval_db, load_enron

HERE = os.path.dirname(os.path.abspath(__file__))


def find(*parts):
    """First existing path among the candidate locations for the given parts."""
    for base in (os.path.join(HERE, ".."), HERE, "."):
        p = os.path.abspath(os.path.join(base, *parts))
        if os.path.exists(p):
            return p
    sys.exit("Could not find " + os.path.join(*parts) + ". Run this from inside the relationship-email-assistant/sync folder.")


def eval_db():
    """Path to the Enron evaluation database, building it once if missing."""
    out = os.path.join(HERE, "enron_eval.db")
    if not os.path.exists(out):
        print("Building enron_eval.db (one time)…")
        print(build_eval_db.build(find("eval", "data", "processed", "messages.jsonl"), find("eval", "data", "processed", "contacts.jsonl"), out))
    return out


def my_addresses(case):
    """The user's addresses in a golden case: senders of sent mail and recipients of received mail."""
    return sorted({m["from"].lower() for m in case["history"] if m.get("direction") == "sent"} |
                  {a.lower() for m in case["history"] if m.get("direction") == "received" for a in m.get("to", [])})


def fake_models(con):
    """Models that return a fixed draft at zero cost, for running without a key."""
    def call(system, user):
        return {"text": "Hi,\n\nThanks for your note. I will get back to you shortly.\n\nBest", "prompt_tokens": 100, "completion_tokens": 20, "usd": 0.0}
    return M.Models(con, {r: {"name": "fake", "call": call} for r in M.ROLES})


def run_case(case, path, fake):
    """Draft a reply for one golden case on a fresh copy of the database."""
    con = g.copy_db(path)
    g.apply_case(con, case)
    inc = case["incoming"]
    me = my_addresses(case) or ["me@example.com"]
    tid = "gmail:check-" + case["id"]
    db.add_email(con, "gmail", "check-" + case["id"], load_enron.to_iso(inc["date"]), inc["from"], to=me, subject=inc.get("subject", ""),
                 body=inc.get("body", ""), thread_id=tid, sender_name=inc.get("from_name"))
    con.commit()
    models = fake_models(con) if fake else M.real_models(con)
    ctx = drafting.Ctx(models, me, retriever_factory=lambda a: drafting.make_retriever(con, a, models))
    t0 = time.time()
    r = drafting.write_reply(con, ctx, tid)
    return r, time.time() - t0


def main():
    """Run selected golden cases with the real or fake models."""
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    fake = "--fake" in sys.argv
    ids = args or ["c001", "c002"]
    cases = {c["id"]: c for c in map(json.loads, open(find("eval", "data", "golden_set.jsonl")))}
    path = eval_db()
    for cid in ids:
        r, secs = run_case(cases[cid], path, fake)
        print("=" * 70)
        print(f"{cid}  bucket={cases[cid]['bucket']}  {secs:.1f}s  cost=${r.get('cost_usd', 0):.4f}")
        print("-" * 70)
        print(r.get("text") or r.get("content") or r)
        print("-" * 70)
        print("what was in the context:", json.dumps(r.get("context") or r.get("audit") or {k: v for k, v in r.items() if k not in ("text", "content")}, default=str)[:900])
        print("the real reply he sent:", (cases[cid]["reference_reply"].get("body") or "")[:400].replace("\n", " "))


if __name__ == "__main__":
    main()
