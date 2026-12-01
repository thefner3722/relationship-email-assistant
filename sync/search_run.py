"""Search test that saves every result as it goes and can be re-run to continue.   python3 -u search_run.py

Runs the 61 cases through two sets of setups and prints two tables per set.
Every (case, setup) result is saved in private/search_rows.jsonl, so a crash or a stop loses nothing: run again and it continues.
"""
import json, os, sys
import db, models as M, search
from search_check import snapshot, seen_by_ai, threads_of, CONTACT, PRIV

ROWS = os.path.join(PRIV, "search_rows.jsonl")
R = dict(keyword=True, vector=True)
SETS = {
    "A. first test (with taking turns)": [
        ("keyword only", dict(keyword=True, vector=False)), ("meaning only", dict(keyword=False, vector=True)),
        ("both combined (today)", R), ("1 both, taking turns", dict(R, merge="union")),
        ("2 re-rank a pool of 50", dict(R, merge="union", use_rerank=True, rerank_pool=50)),
        ("3 split the question", dict(R, merge="union", split=True)),
        ("3+2 split + re-rank 50", dict(R, merge="union", split=True, use_rerank=True, rerank_pool=50))],
    "B. fair test (today's merge, no taking turns)": [
        ("both combined (today)", R),
        ("2 re-rank 50", dict(R, use_rerank=True, rerank_pool=50)),
        ("3 split", dict(R, split=True)),
        ("3+2 split + re-rank 50", dict(R, split=True, use_rerank=True, rerank_pool=50)),
        ("3+2 split + re-rank 100", dict(R, split=True, use_rerank=True, rerank_pool=100))],
    "D. the same best setups with the cheap model (gpt-6-luna) as re-ranker": [
        ("both combined (today)", R),
        ("cheap: re-rank 50", dict(R, use_rerank=True, rerank_pool=50, rr="rerank_small")),
        ("cheap: re-rank 100, no split", dict(R, use_rerank=True, rerank_pool=100, pool_k=100, rr="rerank_small")),
        ("cheap: split + re-rank 100", dict(R, split=True, use_rerank=True, rerank_pool=100, rr="rerank_small"))],
    "C. what matters in the best setup (pool size vs split)": [
        ("both combined (today)", R),
        ("re-rank 100, no split", dict(R, use_rerank=True, rerank_pool=100, pool_k=100)),
        ("split + re-rank 150", dict(R, split=True, use_rerank=True, rerank_pool=150, pool_k=100))],
}


def load():
    """Load saved result rows keyed by (case, config)."""
    rows = {}
    if os.path.exists(ROWS):
        for line in open(ROWS):
            if line.strip():
                r = json.loads(line); rows[(r["case"], r["config"])] = r
    return rows


def save(r):
    """Append one result row to the results file."""
    with open(ROWS, "a") as f:
        f.write(json.dumps(r) + "\n")


def tables(title, configs, cases, rows):
    """Print the comparison tables for the finished cases."""
    names = [n for n, _ in configs]
    done = [c for c in cases if all((c["case"], n) in rows for n in names)]
    print("\n" + "=" * 78); print(f"{title}   ({len(done)} of {len(cases)} cases finished)")
    print("\nTABLE 1  cases where ALL needed emails were found     (needs 1 / 2 / 3 emails / total)")
    t2 = []
    for n in names:
        a = {1: [0, 0], 2: [0, 0], 3: [0, 0]}; e = {1: [0, 0], 2: [0, 0], 3: [0, 0]}
        for c in done:
            r = rows[(c["case"], n)]; k = c["need"]
            a[k][0] += r["got"] == r["need"]; a[k][1] += 1; e[k][0] += r["got"]; e[k][1] += r["need"]
        f = lambda d: "   ".join(f"{d[k][0]:>2}/{d[k][1]:<3}" for k in (1, 2, 3)) + f"   {sum(d[k][0] for k in d):>3}/{sum(d[k][1] for k in d)}"
        print(f"  {n:26s} {f(a)}"); t2.append((n, f(e)))
    print("\nTABLE 2  needed emails found, out of total            (needs 1 / 2 / 3 emails / total)")
    for n, s in t2:
        print(f"  {n:26s} {s}")


def main():
    """Run the search configurations on the private cases and print the tables."""
    cases = json.load(open(os.path.join(PRIV, "search_cases.json")))
    con = db.connect(snapshot())
    mod = M.real_models(con)
    if mod.embed is None:
        sys.exit("Needs the OpenAI key (eval/.env).")
    rows = load(); splits = {}
    order = [(t, n, kw) for t, cs in SETS.items() for n, kw in cs]
    key = lambda t, n: n if (t[0] == "A" or n == "both combined (today)") else t[0] + ": " + n   # A keeps its names so the saved first run fits
    try:
        for c in cases:
            inc = c["incoming"]; CONTACT[0] = c["contact"]
            q = f"{inc.get('subject', '')}\n{(inc.get('body') or '')[:1500]}\n"
            need = [threads_of(con, g) for g in c["needed"]]
            done_here = set()
            for t, n, kw in order:
                kk = key(t, n)
                if (c["case"], kk) in rows or kk in done_here:
                    continue
                kw = dict(kw); rr = kw.pop("rr", "rerank")
                if kw.pop("split", False):
                    if c["case"] not in splits:
                        splits[c["case"]] = search.split_query(mod.fn("rerank"), q)
                    kw["queries"] = splits[c["case"]]
                out = search.search(con, c["contact"], q, k=20, before=inc["date"], embed=mod.embed, embed_model=mod.embed_model,
                                    call_model=mod.fn(rr) if kw.get("use_rerank") else None, **kw)
                ids = [r["email_id"] for r in out["results"]]
                seen = seen_by_ai(con, ids, inc["date"])
                st = {con.execute("SELECT thread_id FROM emails WHERE id=?", (i,)).fetchone()[0] for i in seen}
                hits = [bool(x & st) for x in need]
                r = {"case": c["case"], "config": kk, "need": len(need), "got": sum(hits), "hits": hits, "seen": len(seen)}
                rows[(c["case"], kk)] = r; save(r); done_here.add(kk)
            print(f"{c['case']:16s} needs {c['need']}  done", flush=True)
    except Exception as e:
        print(f"\nSTOPPED: {type(e).__name__}: {str(e)[:200]}\nEverything finished so far is saved. Fix it and run again to continue.")
    rows = load()
    for title, configs in SETS.items():
        remap = {(c["case"], n): rows[(c["case"], key(title, n))] for c in cases for n, _ in configs if (c["case"], key(title, n)) in rows}
        tables(title, configs, cases, remap)
    print(f"\nSpent on model calls this run: ${mod.totals()['usd']:.4f}")


if __name__ == "__main__":
    main()
