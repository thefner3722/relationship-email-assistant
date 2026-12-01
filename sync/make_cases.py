"""Builds many search test cases from your own mailbox.   python3 make_cases.py [per_contact=6]

For each contact it picks 1, 1, 2, 2, 3, 3 old emails (different threads where possible), asks ChatGPT to write the incoming
email that can only be answered with them (not repeating their wording), then runs the same two-way check as validate_cases.py
and keeps only the cases that pass. Output: private/search_cases.json (the Rauf cases are kept).
Works on private/snapshot.db. Costs about 2-4 cents per contact.
"""
import json, os, random, re, sys
import db, models as M, validate_cases as V

HERE = os.path.dirname(os.path.abspath(__file__))
PRIV = os.path.join(HERE, "private")
NOW = "2026-10-24T12:00:00"
CONTACTS = ["diana.chavlah@gmail.com", "fredrik.sarman@fylgia.se", "charlotte@foso.se", "flora@lyvly.uk", "ed.watts@goodmanmasson.com",
            "muthigi.pranav@gmail.com", "sofie_nyrerod@mckinsey.com", "jens.lindau@akademssr.se", "marc.harris@dangoor-associates.com",
            "james.heath@greenwichpartners.co.uk", "ashleykelly@google.com", "iza.stattin@bring.com", "milleranalysis@hushmail.com",
            "tom.davis@per-people.com", "magnus@alfainvest.se", "pradeep.upadhyay@consultingpoint.com"]
SYS = ('You write test emails for an email assistant. You get 1-3 OLD EMAILS between Thomas and one contact. Write ONE NEW incoming email '
       'from the contact to Thomas, 2-4 sentences, in the language of the old emails, that Thomas can only answer well by using ALL the '
       'old emails. Do not copy their wording (use other words for the same things). Do not include any answer. Also give 1-3 short '
       'exact strings (a name, number, date or distinctive word) that the answer must contain and that appear in the old emails. '
       'JSON only: {"subject": "...", "body": "...", "facts": ["..."]}')


def clean(b):
    """Strip quoted replies and quoted lines from an email body."""
    b = re.split(r"\n\s*(On .{5,80} wrote:|Den .{5,80} skrev|From:|-----Original)", b or "")[0]
    return "\n".join(l for l in b.splitlines() if not l.startswith(">")).strip()


def candidates(con, addr, cutoff="2023-10-24"):
    """Emails from an address after the cutoff, as candidate cases."""
    rows = con.execute("""SELECT DISTINCT e.id, e.thread_id, e.sent_at, e.subject, e.body FROM emails e JOIN participants p ON p.email_id=e.id
                          WHERE lower(p.address)=? AND e.sent_at>=? AND e.sent_at<? ORDER BY e.sent_at""", (addr, cutoff, NOW)).fetchall()
    out = []
    for r in rows:
        b = clean(r["body"])
        if 300 <= len(b) <= 2500:
            out.append((r["id"], r["thread_id"], r["sent_at"], r["subject"], b))
    return out


def pick(cands, n, rng):
    """Pick n candidates from different threads at random, or None if not possible."""
    if len(cands) < n:
        return None
    for _ in range(20):
        s = rng.sample(cands, n)
        if len({x[1] for x in s}) == n or n == 1:
            return s
    return rng.sample(cands, n)


def main():
    """Build search cases from the private snapshot database."""
    per = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    path = os.path.join(PRIV, "snapshot.db")
    con = db.connect(path)
    mod = M.real_models(con)
    ask = mod.fn("drafter")
    rng = random.Random(7)
    keep = [c for c in json.load(open(os.path.join(PRIV, "search_cases.json"))) if c["case"].startswith("rauf")]
    plan = [1, 1, 2, 2, 3, 3][:per]
    new = []
    for addr in CONTACTS:
        cands = candidates(con, addr)
        tag = addr.split("@")[0].replace(".", "").replace("_", "")[:10]
        print(f"{addr}: {len(cands)} usable emails")
        for k, n in enumerate(plan):
            chosen = pick(cands, n, rng)
            if not chosen:
                continue
            old = "\n\n---\n\n".join(f"[{c[2][:10]}] {c[3]}\n{c[4][:1500]}" for c in chosen)
            try:
                g = V.parse(ask(SYS, "OLD EMAILS:\n" + old))
                if not (g.get("subject") and g.get("body")):
                    continue
            except Exception as ex:
                print("   model error", str(ex)[:80]); continue
            new.append({"case": f"{tag}-{n}{chr(97 + k % 2)}", "contact": addr, "need": n,
                        "incoming": {"from": addr, "from_name": addr.split("@")[0], "date": NOW, "subject": g["subject"], "body": g["body"]},
                        "needed": [[{"id": c[0]}] for c in chosen], "facts": g.get("facts", []), "note": "generated"})
    print(f"{len(new)} cases written, checking them…")
    rows = V.validate(con, new, mod.fn("critic"))
    ok = {r["case"] for r in rows if not r["problems"]}
    for r in rows:
        if r["problems"]:
            print("  dropped", r["case"], "-", "; ".join(r["problems"]))
    good = [c for c in new if c["case"] in ok]
    json.dump(keep + good, open(os.path.join(PRIV, "search_cases.json"), "w"), indent=1, ensure_ascii=False)
    print(f"\nKept {len(good)} of {len(new)} new cases (+{len(keep)} Rauf) -> {len(keep) + len(good)} total.   Spent: ${mod.totals()['usd']:.4f}")


if __name__ == "__main__":
    main()
