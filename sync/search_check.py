"""Does search find the old emails each case needs?   python3 search_check.py [--rerank] [--cases path]

Reads private/search_cases.json. For each case it runs the contact search five ways (keyword, meaning, both, both + newer-first,
and with --rerank also both + model re-rank) using the incoming email as the query, and reports where the needed emails ranked.
Works on a private snapshot copy of assistant.db (private/check_copy.db), so the app and your real database are never touched.
Cost: a few cents of embeddings the first time (cached in the copy), plus one small model call per case with --rerank.
"""
import json, os, shutil, sqlite3, sys
import assemble, db, models as M, search

HERE = os.path.dirname(os.path.abspath(__file__))
PRIV = os.path.join(HERE, "private")
CONFIGS = [("keyword", dict(keyword=True, vector=False)),
           ("meaning", dict(keyword=False, vector=True)),
           ("both", dict(keyword=True, vector=True)),
           ("both+newer", dict(keyword=True, vector=True, time_weight=0.3))]


def snapshot():
    """Path to the private snapshot of the mailbox, copied once from the live database."""
    dst = os.path.join(PRIV, "snapshot.db")
    if not os.path.exists(dst):
        print("Making a private copy of assistant.db (one time, about a minute)…")
        tmp = dst + ".part"
        shutil.copyfile(os.path.join(HERE, "assistant.db"), tmp)
        wal = os.path.join(HERE, "assistant.db-wal")
        if os.path.exists(wal):
            shutil.copyfile(wal, tmp + "-wal")
        c = sqlite3.connect(tmp); c.execute("PRAGMA wal_checkpoint(TRUNCATE)"); c.close()
        for ext in ("-wal", "-shm"):
            if os.path.exists(tmp + ext) and os.path.getsize(tmp + ext) == 0:
                os.remove(tmp + ext)
        os.replace(tmp, dst)
    return dst


def seen_by_ai(con, ids, before):
    """What the app really puts in the prompt: results in rank order, as many as fit in the past-emails budget."""
    pool = {e["id"]: e for e in db.contact_pool(con, CONTACT[0], before)}
    found = [pool[i] for i in ids if i in pool]
    kept, _ = assemble._fit([assemble._fmt_email(con, e) for e in found], assemble.DEFAULT_BUDGETS["past_emails"] * assemble.CHARS_PER_TOKEN)
    return [e["id"] for e in found[:len(kept)]]


def threads_of(con, group):
    """Thread ids of a group of emails."""
    return {con.execute("SELECT thread_id FROM emails WHERE id=?", (g["id"],)).fetchone()[0] for g in group}


CONTACT = [None]


def main():
    """Run the private search cases and print how many expected emails were found."""
    use_rerank = "--no-rerank" not in sys.argv
    cases = json.load(open(os.path.join(PRIV, "search_cases.json")))
    con = db.connect(snapshot())
    mod = M.real_models(con)
    if mod.embed is None:
        sys.exit("Meaning search needs the OpenAI key (eval/.env). Not found, so nothing was run.")
    configs = [("keyword only", dict(keyword=True, vector=False)), ("meaning only", dict(keyword=False, vector=True)),
               ("both combined (today)", dict(keyword=True, vector=True)),
               ("1 both, taking turns", dict(keyword=True, vector=True, merge="union")),
               ("2 re-rank a pool of 50", dict(keyword=True, vector=True, merge="union", use_rerank=True, rerank_pool=50)),
               ("3 split the question", dict(keyword=True, vector=True, merge="union", split=True)),
               ("3+2 split + re-rank 50", dict(keyword=True, vector=True, merge="union", split=True, use_rerank=True, rerank_pool=50))]
    if "--fair" in sys.argv:   # each idea alone, on top of today's merge
        configs = [configs[2],
                   ("2 re-rank 50 (today's merge)", dict(keyword=True, vector=True, use_rerank=True, rerank_pool=50)),
                   ("3 split (today's merge)", dict(keyword=True, vector=True, split=True)),
                   ("3+2 split + re-rank 50 (today's merge)", dict(keyword=True, vector=True, split=True, use_rerank=True, rerank_pool=50))]
    splits = {}
    tally = {n: {"all": 0, "cases": 0, "parts": 0, "got": 0, "emails": 0, "by": {1: [0, 0], 2: [0, 0], 3: [0, 0]}} for n, _ in configs}
    for c in cases:
        inc = c["incoming"]; CONTACT[0] = c["contact"]
        q = f"{inc.get('subject', '')}\n{(inc.get('body') or '')[:1500]}\n"          # the same query the app builds
        need = [threads_of(con, g) for g in c["needed"]]
        print("=" * 70)
        print(f"{c['case']}  needs {c['need']} email(s)")
        for name, kw in configs:
            kw = dict(kw)
            if kw.pop("split", False):
                kw["queries"] = splits.setdefault(c["case"], search.split_query(mod.fn("rerank"), q))
            out = search.search(con, c["contact"], q, k=20, before=inc["date"], embed=mod.embed, embed_model=mod.embed_model,
                                call_model=mod.fn("rerank") if kw.get("use_rerank") else None, **kw)
            ids = [r["email_id"] for r in out["results"]]
            seen = seen_by_ai(con, ids, inc["date"])
            seen_threads = {con.execute("SELECT thread_id FROM emails WHERE id=?", (i,)).fetchone()[0] for i in seen}
            got = sum(1 for t in need if t & seen_threads)
            t = tally[name]; t["cases"] += 1; t["parts"] += len(need); t["got"] += got; t["all"] += got == len(need); t["emails"] += len(seen)
            b = t["by"].setdefault(c["need"], [0, 0]); b[0] += got == len(need); b[1] += 1
            print(f"  {name:26s} AI sees {len(seen):2d} emails, {got}/{len(need)} of the needed ones are among them")
    print("=" * 70)
    print("TOTAL                       cases fully covered   needed emails seen   avg emails the AI sees")
    for name, t in tally.items():
        print(f"  {name:26s}  {t['all']}/{t['cases']}                   {t['got']}/{t['parts']}                {t['emails']/max(t['cases'],1):.1f}")
    print("\nBY HOW MANY EMAILS A CASE NEEDS (cases fully covered)")
    print(f"  {'':26s}  1 email     2 emails    3 emails")
    for name, t in tally.items():
        print(f"  {name:26s}  " + "    ".join(f"{t['by'][k][0]:>2}/{t['by'][k][1]:<2}   " for k in (1, 2, 3)))
    print(f"\nSpent on model calls: ${mod.totals()['usd']:.4f}")


if __name__ == "__main__":
    main()
