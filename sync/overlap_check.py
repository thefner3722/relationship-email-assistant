"""How much do keyword search and meaning search overlap?   python3 overlap_check.py

For every needed email in private/search_cases.json: found by keyword only, by meaning only, by both, or by neither
(what the AI would actually see, same rules as search_check.py). Also how many of the ~15 emails shown are the same
in both lists. Search only: costs almost nothing.
"""
import json, os
import db, models as M, search
import search_check as SC


def main():
    """Compare keyword and vector search hits on the private search cases."""
    cases = json.load(open(os.path.join(SC.PRIV, "search_cases.json")))
    con = db.connect(SC.snapshot())
    mod = M.real_models(con)
    tot = {n: {"both": 0, "kw": 0, "mean": 0, "none": 0} for n in (1, 2, 3)}
    same = []
    for c in cases:
        inc = c["incoming"]; SC.CONTACT[0] = c["contact"]
        q = f"{inc.get('subject', '')}\n{(inc.get('body') or '')[:1500]}\n"
        seen = {}
        for name, kw in (("kw", dict(keyword=True, vector=False)), ("mean", dict(keyword=False, vector=True))):
            out = search.search(con, c["contact"], q, k=20, before=inc["date"], embed=mod.embed, embed_model=mod.embed_model, **kw)
            ids = SC.seen_by_ai(con, [r["email_id"] for r in out["results"]], inc["date"])
            seen[name] = ids
        th = {k: {con.execute("SELECT thread_id FROM emails WHERE id=?", (i,)).fetchone()[0] for i in v} for k, v in seen.items()}
        for g in [SC.threads_of(con, g) for g in c["needed"]]:
            a, b = bool(g & th["kw"]), bool(g & th["mean"])
            tot[c["need"]]["both" if a and b else "kw" if a else "mean" if b else "none"] += 1
        s1, s2 = set(seen["kw"]), set(seen["mean"])
        same.append(len(s1 & s2) / max(1, len(s1 | s2)))
    print("NEEDED EMAILS, by which search found them (what the AI would see)")
    print(f"  {'':12s}{'both':>8s}{'only keyword':>14s}{'only meaning':>14s}{'neither':>9s}")
    for n in (1, 2, 3):
        t = tot[n]; print(f"  needs {n}     {t['both']:>8d}{t['kw']:>14d}{t['mean']:>14d}{t['none']:>9d}")
    t = {k: sum(tot[n][k] for n in tot) for k in ("both", "kw", "mean", "none")}
    print(f"  all          {t['both']:>8d}{t['kw']:>14d}{t['mean']:>14d}{t['none']:>9d}")
    print(f"\nThe two lists of ~15 emails share on average {100 * sum(same) / len(same):.0f}% of their emails.")


if __name__ == "__main__":
    main()
