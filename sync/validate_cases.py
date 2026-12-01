"""Does each test case make sense?   python3 validate_cases.py

For every case in private/search_cases.json a second model (the same ChatGPT, with a checking prompt) is asked:
  1. Given the incoming email AND the needed old emails, can the question be answered? Is every needed email really used?
  2. Given the incoming email alone, can it already be answered? (If yes, the case tests nothing.)
Locally it also checks that each required fact appears in the needed emails, and how many words the incoming email shares with
them (few shared words = keyword search cannot find them, only meaning search can).
Costs a few cents. Works on private/snapshot.db (made by search_check.py), never your live database.
"""
import json, os, re, sys
import db, models as M

HERE = os.path.dirname(os.path.abspath(__file__))
PRIV = os.path.join(HERE, "private")
SYS = ("You check test cases for an email assistant. Answer with JSON only: "
       '{"answerable": true/false, "uses_every_email": true/false, "missing": "what is missing, or empty", "answer": "one-line answer"}')
SYS_ALONE = ('You check test cases for an email assistant. Answer with JSON only: '
             '{"answerable": true/false, "answer": "one-line answer or empty"}')


def words(t):
    """Set of words of four or more letters in a text."""
    return {w for w in re.findall(r"[a-zåäöA-ZÅÄÖ]{4,}", (t or "").lower())}


def body(con, i):
    """Date, subject and the first 3000 characters of an email's body."""
    r = con.execute("SELECT sent_at, subject, body FROM emails WHERE id=?", (i,)).fetchone()
    return f"[{r['sent_at'][:10]}] {r['subject']}\n{(r['body'] or '')[:3000]}"


def parse(text):
    """Parse the first JSON object in a model answer, or None."""
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        return json.loads(m.group(0))
    except Exception:
        return {}


def validate(con, cases, ask):
    """Ask the model whether each case's expected emails answer its question."""
    rows = []
    for c in cases:
        inc = c["incoming"]
        q = f"{inc['subject']}\n{inc['body']}"
        needed_ids = [g[0]["id"] for g in c["needed"]]
        needed = [body(con, i) for i in needed_ids]
        alltext = "\n".join(needed).lower()
        facts = {f: f.lower() in alltext for f in c.get("facts", [])}
        shared = [len(words(q) & words(n)) for n in needed]
        with_ = parse(ask(SYS, "INCOMING EMAIL:\n" + q + "\n\nOLD EMAILS:\n" + "\n\n---\n\n".join(needed)))
        alone = parse(ask(SYS_ALONE, "INCOMING EMAIL:\n" + q + "\n\n(no other emails)"))
        problems = []
        if not with_.get("answerable"): problems.append("cannot be answered even with the needed emails")
        if with_.get("answerable") and not with_.get("uses_every_email"): problems.append("not every needed email is used")
        if alone.get("answerable"): problems.append("answerable without any old email")
        for f, ok in facts.items():
            if not ok: problems.append(f"fact '{f}' not in the needed emails")
        rows.append({"case": c["case"], "need": c["need"], "shared_words": shared, "facts": facts, "with": with_, "alone": alone, "problems": problems})
    return rows


def main():
    """Validate the private search cases and print the verdicts."""
    cases = json.load(open(os.path.join(PRIV, "search_cases.json")))
    path = os.path.join(PRIV, "snapshot.db")
    if not os.path.exists(path):
        sys.exit("Run search_check.command first (it makes the private copy of your emails).")
    con = db.connect(path)
    mod = M.real_models(con)
    ask = mod.fn("critic")
    rows = validate(con, cases, ask)
    for r in rows:
        print("=" * 66)
        print(f"{r['case']}  needs {r['need']}   words shared with each needed email: {r['shared_words']}")
        print("  with the needed emails:", r["with"].get("answer", "?")[:160])
        print("  without them          :", "CAN answer" if r["alone"].get("answerable") else "cannot answer (good)")
        print("  verdict               :", "OK" if not r["problems"] else "PROBLEM: " + "; ".join(r["problems"]))
    ok = sum(1 for r in rows if not r["problems"])
    print("=" * 66)
    print(f"{ok}/{len(rows)} cases are fine.   Spent: ${mod.totals()['usd']:.4f}")


if __name__ == "__main__":
    main()
