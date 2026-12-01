"""Try the commitment reader on one contact, using the model set up in eval/.env (your M2 setup).

Usage (from the sync folder):
  python3 run_commitments.py anna@firm.com --me you@gmail.com,you@alias.com [--since 2026-10-01] [--name "Anna Berg"]

--recent 14  run on everyone you emailed in the last 14 days (creates a contact for each)
--since   only read emails after this date (keeps the first test small and cheap)
It creates the contact if it does not exist, reads the emails, prints the commitments found and what it cost.
Run it again later and it only reads newer emails. Add --reread to start from scratch (deletes this contact's commitments first).
"""
import argparse, os, sys
import db, commitments_in


def eval_dir():
    """Locate the eval/ folder so its config and providers can be imported."""
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.path.join(here, "..", "eval"), os.path.join(here, "eval"), "eval", os.path.join("..", "eval")):
        if os.path.exists(os.path.join(p, "config.py")):
            return os.path.abspath(p)
    sys.exit("Could not find the eval folder (needs eval/config.py and eval/.env). Run this from inside your project.")


def eval_model():
    """call_model(system, user) on GEN_PROVIDER / GEN_MODEL from eval/.env, with token counting. Returns (fn, totals, model)."""
    sys.path.insert(0, eval_dir())
    import config, providers
    totals = {"calls": 0, "in": 0, "out": 0, "usd": 0.0}
    def call(system, user):
        r = providers.call_model(config.GEN_PROVIDER, config.GEN_MODEL, system + "\n\n" + user, max_tokens=2000, temperature=1)
        totals["calls"] += 1; totals["in"] += r["prompt_tokens"]; totals["out"] += r["completion_tokens"]
        try:
            pi, po = config.price_for(r["model"], r["backend"])
            totals["usd"] += (r["prompt_tokens"] * pi + r["completion_tokens"] * po) / 1e6
        except KeyError:
            pass
        return r["text"]
    return call, totals, config.GEN_MODEL


def recent_people(con, mine, since):
    """Everyone you sent an email to since this date (not yourself), most emails first."""
    q = ",".join("?" * len(mine))
    return [r["address"] for r in con.execute(
        f"""SELECT p.address, COUNT(*) n FROM participants p
            JOIN emails e ON e.id = p.email_id
            JOIN participants f ON f.email_id = e.id AND f.role = 'from' AND f.address IN ({q})
            WHERE p.role IN ('to','cc') AND p.address NOT IN ({q}) AND e.sent_at >= ?
            GROUP BY p.address ORDER BY n DESC""", (*mine, *mine, since))]


def run_one(con, address, mine, since, name, reread, call_model):
    """Extract commitments from one contact's emails, creating the contact if needed."""
    cid = db.contact_id_for(con, address)
    if cid is None:
        cid = db.add_contact(con, address, name, status="active")
        print(f"Created contact {address}")
    if reread:
        con.execute("DELETE FROM commitments WHERE contact_id=?", (cid,)); con.commit()
        db.reset_commitments_marker(con, cid)
    if since and db.commitments_marker(con, cid) is None:
        db.set_commitments_marker(con, cid, since + "T00:00:00")
    n = len(db.emails_to_check(con, address, db.commitments_marker(con, cid)))
    if n == 0:
        return 0
    print(f"{address}: reading {n} emails ...")
    stats = commitments_in.check_contact(con, cid, call_model, mine)
    print(" ", stats)
    rows = db.commitments_as_of(con, cid, "9999-12-31T00:00:00")
    for r in rows:
        src = con.execute("SELECT sent_at, subject FROM emails WHERE id=?", (r["opened_email_id"],)).fetchone()
        print(f"  [{r['status']:8}] {r['direction']:11} {r['text']}\n             from: {src['sent_at'][:10] if src else '?'}  {src['subject'][:60] if src else ''}")
    return len(rows)


def main(argv=None, call_model=None, totals=None, model="(test)"):
    """Command line entry point for the commitments extraction."""
    ap = argparse.ArgumentParser()
    ap.add_argument("address", nargs="?"); ap.add_argument("--me", required=True)
    ap.add_argument("--since"); ap.add_argument("--name"); ap.add_argument("--reread", action="store_true")
    ap.add_argument("--recent", type=int, metavar="DAYS", help="run on everyone you emailed in the last DAYS days")
    a = ap.parse_args(argv)
    if not a.address and not a.recent:
        ap.error("give an address, or --recent DAYS")
    if call_model is None:
        call_model, totals, model = eval_model()
    con = db.connect(db.default_path())
    mine = [x.strip().lower() for x in a.me.split(",")]
    if a.recent:
        import datetime
        since = (datetime.date.today() - datetime.timedelta(days=a.recent)).isoformat()
        people = recent_people(con, mine, since)
        print(f"{len(people)} people you emailed since {since}. Model: {model}\n")
        total = 0
        for p in people:
            total += run_one(con, p, mine, since, None, a.reread, call_model)
        print(f"\nTotal commitments across {len(people)} contacts: {total}")
    else:
        run_one(con, a.address, mine, a.since, a.name, a.reread, call_model)
    if totals:
        print(f"\nModel calls: {totals['calls']}, tokens in {totals['in']}, out {totals['out']}, cost about ${totals['usd']:.3f}")


if __name__ == "__main__":
    main()
