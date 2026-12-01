"""Search: finding the right past emails for one contact.

Four parts, each usable alone:
  search_keyword   BM25 word match over the contact's emails.
  search_vector    meaning match: each email is turned into numbers (embedding), compared by cosine.
  rerank           one model call re-orders the top candidates.
  search           keyword and/or meaning, merged, optionally re-ranked. Every part can be switched on or off.
  answer_with_search   the model may ask for up to 3 searches while it works (search as a tool).

Everything searches only the contact's pool (sender, recipient or CC) and only emails strictly before `before`
(the no-peeking cutoff), exactly like db.contact_pool.

The embedding function and the model are passed in, so tests run without them:
  embed(list_of_texts) -> list_of_vectors        call_model(system, user) -> text
"""
import math, re, time
from collections import Counter
import numpy as np
import db
from commitments_in import ask_json, ModelError

TOKEN = re.compile(r"\w+", re.UNICODE)
STOP = set("a an and are as at be but by for from has have i if in is it me my of on or our so that the their them "
           "then there they this to was we were will with you your".split())
EMBED_CHARS = 6000        # an email is cut to this many characters before embedding
SNIPPET = 500             # characters of each email shown to the re-ranker


def tokens(text):
    """Lower-cased word tokens of a text, without stop words."""
    return [t for t in TOKEN.findall((text or "").lower()) if t not in STOP and len(t) > 1]


def doc_text(e):
    """What is searched: the subject (counted twice, it is the best summary) and the body."""
    return f"{e['subject']} {e['subject']} {e['body'] or ''}"


def _brief(e):
    """Short dict (id, date, subject) for an email row."""
    return {"email_id": e["id"], "sent_at": e["sent_at"], "subject": e["subject"]}


# ---------------------------------------------------------------- keyword

def search_keyword(con, address, query, k=20, before=None, pool=None):
    """BM25 over the contact's emails. Returns [{email_id, score, ...}] best first; emails with no match are left out."""
    emails = pool if pool is not None else db.contact_pool(con, address, before)
    q = list(dict.fromkeys(tokens(query)))
    if not emails or not q:
        return []
    docs = [Counter(tokens(doc_text(e))) for e in emails]
    lens = [sum(d.values()) for d in docs]
    avg = (sum(lens) / len(lens)) or 1.0
    n = len(docs)
    df = {t: sum(1 for d in docs if t in d) for t in q}
    k1, b = 1.5, 0.75
    out = []
    for e, d, ln in zip(emails, docs, lens):
        s = 0.0
        for t in q:
            f = d.get(t, 0)
            if not f:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            s += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * ln / avg))
        if s > 0:
            out.append({**_brief(e), "score": s})
    out.sort(key=lambda r: (-r["score"], r["sent_at"], r["email_id"]))
    return out[:k]


# ---------------------------------------------------------------- meaning (vector)

def _blob(vec):
    """Pack a float vector as bytes for storage."""
    return np.asarray(vec, dtype=np.float32).tobytes()


def _vec(blob):
    """Unpack a stored vector back to a float32 array."""
    return np.frombuffer(blob, dtype=np.float32)


def embed_missing(con, emails, embed, model, batch=64, now=None):
    """Embeds the emails that have no vector yet for this model, in batches. Returns how many were embedded.
    Safe to run again: it only does what is missing, and each batch is saved before the next."""
    have = {r[0] for r in con.execute("SELECT email_id FROM embeddings WHERE model=?", (model,))}
    todo = [e for e in emails if e["id"] not in have]
    for i in range(0, len(todo), batch):
        part = todo[i:i + batch]
        t0 = time.time()
        vecs = embed([doc_text(e)[:EMBED_CHARS] for e in part])
        if len(vecs) != len(part):
            raise ValueError("The embedding function returned the wrong number of vectors")
        con.executemany("INSERT OR REPLACE INTO embeddings (email_id, model, vector) VALUES (?,?,?)",
                        [(e["id"], model, _blob(v)) for e, v in zip(part, vecs)])
        con.commit()
        db.log_request(con, "embed", model=model, input_tokens=getattr(embed, "last_tokens", None),
                       latency_ms=int((time.time() - t0) * 1000))
    return len(todo)


def search_vector(con, address, query, embed, model, k=20, before=None, pool=None):
    """Cosine similarity between the query and each email. Embeds any email that has no vector yet."""
    emails = pool if pool is not None else db.contact_pool(con, address, before)
    if not emails or not (query or "").strip():
        return []
    embed_missing(con, emails, embed, model)
    ids = [e["id"] for e in emails]
    rows = {r[0]: r[1] for r in con.execute(
        "SELECT email_id, vector FROM embeddings WHERE model=? AND email_id IN (%s)" % ",".join("?" * len(ids)),
        (model, *ids))}
    mat = np.vstack([_vec(rows[i]) for i in ids]).astype(np.float64)
    mat /= np.linalg.norm(mat, axis=1, keepdims=True) + 1e-12
    qv = np.asarray(embed([query[:EMBED_CHARS]])[0], dtype=np.float64)
    qv /= np.linalg.norm(qv) + 1e-12
    sims = mat @ qv
    out = [{**_brief(e), "score": float(s)} for e, s in zip(emails, sims)]
    out.sort(key=lambda r: (-r["score"], r["sent_at"], r["email_id"]))
    return out[:k]


# ---------------------------------------------------------------- merge

def merge_ranked(lists, k=60):
    """Reciprocal rank fusion: an email near the top of any list ranks high. Returns [{email_id, score, ...}]."""
    score, info = Counter(), {}
    for lst in lists:
        for rank, r in enumerate(lst, 1):
            score[r["email_id"]] += 1.0 / (k + rank)
            info.setdefault(r["email_id"], _brief_from(r))
    return [{**info[i], "score": s} for i, s in sorted(score.items(), key=lambda x: (-x[1], x[0]))]


def keep_best(merged, lists, n):
    """The best n hits of each list always stay at the front, taking turns; the rest keeps its merged order (M4, to-do item 1h).
    Why: in the merged ranking an email scores by its place in BOTH lists. An email that is first for the keywords but missing from
    the meaning list (or the other way round) can be pushed out of the top 20 by emails that are only middling in both. That is
    how a fact stated once early in a very long thread was lost: in the long-thread safety cases keyword search ranked the email
    with the fact first, and the draft still did not get it."""
    seen, front = set(), []
    for rank in range(n):
        for lst in lists:
            if rank < len(lst) and lst[rank]["email_id"] not in seen:
                seen.add(lst[rank]["email_id"]); front.append(lst[rank]["email_id"])
    by = {r["email_id"]: r for r in merged}
    return [by[i] for i in front if i in by] + [r for r in merged if r["email_id"] not in seen]


def merge_union(lists):
    """Takes turns: best of list 1, best of list 2, ..., then second of list 1, ... No list can push another out."""
    seen, out = set(), []
    for rank in range(max((len(l) for l in lists), default=0)):
        for lst in lists:
            if rank < len(lst) and lst[rank]["email_id"] not in seen:
                seen.add(lst[rank]["email_id"]); out.append({**_brief_from(lst[rank]), "score": 1.0 / (rank + 1)})
    return out


SYSTEM_SPLIT = """You turn an incoming email into short search queries over the user's earlier emails with this person.
Write 2 to 4 queries, 3 to 8 words each, one for each different thing the email asks about or refers to. Use the topic words
that the earlier emails would contain (names, products, places), not words from the question itself like 'remind' or 'confirm'.
Answer with JSON only: {"queries": ["...", "..."]}"""


def split_query(call_model, text):
    """One small model call. Returns up to 4 short queries; [] if the model fails."""
    try:
        data = ask_json(call_model, SYSTEM_SPLIT, text[:3000])
        return [str(q)[:120] for q in (data.get("queries") or []) if str(q).strip()][:4]
    except Exception:
        return []


def _brief_from(r):
    """Short dict (id, date, subject) for a result row."""
    return {"email_id": r["email_id"], "sent_at": r["sent_at"], "subject": r["subject"]}


# ---------------------------------------------------------------- rank by time

def apply_time_weight(results, ref, weight=0.3, half_life_days=90.0):
    """Newer emails move up. Each score is multiplied by (1 - weight) + weight * decay, where decay halves every
    half_life_days of age (age = days between the email and `ref`, the case date or now). weight 0 changes nothing.
    So with the same match, the newer email always wins; a much better match from long ago can still win."""
    if not weight:
        return list(results)
    from datetime import datetime
    ref_dt = datetime.fromisoformat(ref)
    out = []
    for r in results:
        age = max((ref_dt - datetime.fromisoformat(r["sent_at"])).total_seconds() / 86400.0, 0.0)
        decay = 0.5 ** (age / half_life_days)
        out.append({**r, "score": r["score"] * ((1 - weight) + weight * decay)})
    out.sort(key=lambda r: (-r["score"], r["sent_at"], r["email_id"]))
    return out


# ---------------------------------------------------------------- re-rank

SYSTEM_RERANK = """You help write a reply to an email. Below are the request and a numbered list of past emails with the same contact.
Order the emails by how useful they are for writing a good reply: facts, earlier promises, tone, background the reply needs.
Answer with JSON only: {"order": [<email_id>, ...]} with the most useful first. Use only ids from the list. Leave out emails that are useless."""


def rerank(con, candidates, query, call_model):
    """One model call. Returns (ordered candidates, stats). A bad answer never loses a candidate:
    ids the model invented or repeated are dropped, ids it left out go at the end in their old order.
    If the model fails twice, the old order is kept and stats['failed'] is True."""
    stats = {"model_calls": 1, "invalid": 0, "left_out": 0, "failed": False}
    if len(candidates) < 2:
        stats["model_calls"] = 0
        return list(candidates), stats
    by_id = {c["email_id"]: c for c in candidates}
    parts = []
    for c in candidates:
        e = con.execute("SELECT body FROM emails WHERE id=?", (c["email_id"],)).fetchone()
        parts.append(f"EMAIL {c['email_id']} | {c['sent_at']} | {c['subject']}\n{(e['body'] or '')[:SNIPPET]}")
    user = "Request:\n" + query[:3000] + "\n\nPast emails:\n\n" + "\n\n".join(parts)
    try:
        data = ask_json(call_model, SYSTEM_RERANK, user)
    except ModelError:
        stats["failed"] = True
        stats["model_calls"] = 2
        return list(candidates), stats
    seen, order = set(), []
    for i in data.get("order") or []:
        if i in by_id and i not in seen:
            seen.add(i); order.append(by_id[i])
        else:
            stats["invalid"] += 1
    rest = [c for c in candidates if c["email_id"] not in seen]
    # Emails the model did not mention are not "useless" per se; keep them after the ranked ones.
    stats["left_out"] = len(rest)
    return order + rest, stats


def fit_budget(con, results, max_chars):
    """Keeps results from the top until their bodies would exceed max_chars (always keeps at least one)."""
    out, used = [], 0
    for r in results:
        n = len(con.execute("SELECT body FROM emails WHERE id=?", (r["email_id"],)).fetchone()[0] or "")
        if out and used + n > max_chars:
            break
        out.append(r); used += n
    return out


# ---------------------------------------------------------------- the whole thing

def search(con, address, query, *, keyword=True, vector=True, use_rerank=False, time_weight=0.0, half_life_days=90.0,
           k=20, pool_k=50, before=None,
           embed=None, embed_model=None, call_model=None, max_chars=None, merge="rrf", rerank_pool=None, queries=None,
           skip_if_fits=False, keep_top=0):
    """Finds the emails most useful for `query` in the contact's pool before `before`.
    keyword / vector / use_rerank / time_weight (0 = off) switch each part on or off (for the on/off comparison).
    Returns {"results": [{email_id, sent_at, subject, score}], "info": {...}}."""
    if vector and (embed is None or not embed_model):
        raise ValueError("Meaning search needs embed and embed_model (or pass vector=False)")
    if use_rerank and call_model is None:
        raise ValueError("Re-rank needs call_model (or pass use_rerank=False)")
    if not keyword and not vector:
        raise ValueError("Switch on keyword, vector or both")
    emails = db.contact_pool(con, address, before)
    if skip_if_fits and emails:      # the whole history fits in the prompt: send it all, newest first, no search and no model call
        import assemble
        room = assemble.DEFAULT_BUDGETS["past_emails"] * assemble.CHARS_PER_TOKEN
        if sum(min(len((e["body"] or "").strip()), assemble.EMAIL_CAP) + 150 for e in emails) <= room:
            allr = [{"email_id": e["id"], "sent_at": e["sent_at"], "subject": e["subject"], "score": 1.0} for e in reversed(emails)]
            return {"results": allr, "info": {"pool": len(emails), "candidates": len(emails), "rerank": None, "skipped": "everything fits"}}
    lists = []
    for q in [query] + list(queries or []):                  # extra queries (from splitting the question) are searched the same way
        if keyword:
            lists.append(search_keyword(con, address, q, pool_k, pool=emails))
        if vector:
            lists.append(search_vector(con, address, q, embed, embed_model, pool_k, pool=emails))
    merged = lists[0] if len(lists) == 1 else (merge_union(lists) if merge == "union" else merge_ranked(lists))
    if keep_top and keyword and vector:
        merged = keep_best(merged, lists[:2], keep_top)       # lists[:2] = the keyword and the meaning list of the main query
    info = {"pool": len(emails), "candidates": len(merged), "rerank": None}
    if time_weight:
        from datetime import datetime
        merged = apply_time_weight(merged, before or datetime.now().isoformat(timespec="seconds"), time_weight, half_life_days)
    results = merged[:(rerank_pool or k) if use_rerank else k]
    if use_rerank:
        results, info["rerank"] = rerank(con, results, query, call_model)
        results = results[:k]
    if max_chars:
        results = fit_budget(con, results, max_chars)
    return {"results": results, "info": info}


# ---------------------------------------------------------------- search as a tool

TOOL_SCHEMA = {   # the same tool in the usual function-calling shape, for a model API that supports it
    "name": "search_emails",
    "description": "Search this contact's earlier emails. Use it when the context lacks a fact you need.",
    "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
}

SYSTEM_TOOL = """You are working on the task below. If you lack a fact that earlier emails with this contact may contain, you may search them.
Answer with JSON only, one of:
  {"search": "words to look for"}      to search (at most %d searches in total)
  {"answer": "your final answer"}      when you are done
Search results are added to the task after each search."""


def answer_with_search(call_model, task, search_fn, max_searches=3, budget_usd=None, cost_fn=None):
    """Lets the model ask for searches while it works. search_fn(query) -> list of {email_id, sent_at, subject, snippet?}.
    Stops at max_searches or when cost_fn() passes budget_usd, then forces a final answer.
    Returns {"answer", "searches": [query,...], "stopped": "answered" | "search_limit" | "cost_cap"}."""
    searches, text = [], task
    while True:
        over_cost = budget_usd is not None and cost_fn is not None and cost_fn() >= budget_usd
        must_answer = over_cost or len(searches) >= max_searches
        reason = "cost_cap" if over_cost else "search_limit"
        system = SYSTEM_TOOL % max_searches + ("\nYou may not search any more. Give your final answer now." if must_answer else "")
        data = ask_json(call_model, system, text)
        if "answer" in data:
            return {"answer": str(data["answer"]), "searches": searches, "stopped": reason if must_answer else "answered"}
        q = str(data.get("search", "")).strip()
        if must_answer or not q:       # asked for another search past the limit (or sent nothing useful): stop, no answer
            return {"answer": "", "searches": searches, "stopped": reason if must_answer else "answered"}
        searches.append(q)
        hits = search_fn(q)
        shown = "\n".join(f"- email {h['email_id']} | {h['sent_at'][:10]} | {h['subject']}\n  {h.get('snippet', '')}" for h in hits) or "(no results)"
        text += f"\n\nSearch {len(searches)}: {q}\nResults:\n{shown}"


def ask_with_search(con, address, question, call_model, embed=None, embed_model=None, before=None, max_searches=3,
                    budget_usd=None, cost_fn=None, hits_per_search=5):
    """Answers a question about the contact using only searches of their emails. The model decides what to search for."""
    def search_fn(q):
        out = search(con, address, q, vector=embed is not None, embed=embed, embed_model=embed_model, k=hits_per_search, before=before)
        hits = []
        for r in out["results"]:
            body = con.execute("SELECT body FROM emails WHERE id=?", (r["email_id"],)).fetchone()[0] or ""
            hits.append({**r, "snippet": " ".join(body[:400].split())})
        return hits
    task = f"Contact: {address}\nQuestion: {question}\nYou have no emails yet. Search to find what you need."
    return answer_with_search(call_model, task, search_fn, max_searches=max_searches, budget_usd=budget_usd, cost_fn=cost_fn)


# ---------------------------------------------------------------- command line

def _main():
    """Command line entry point: search one contact's emails."""
    import argparse, os, sys
    ap = argparse.ArgumentParser(description="Search one contact's emails.")
    ap.add_argument("contact"); ap.add_argument("query")
    ap.add_argument("--mode", choices=["keyword", "vector", "both"], default="both")
    ap.add_argument("--rerank", action="store_true"); ap.add_argument("--k", type=int, default=10)
    ap.add_argument("--time-weight", type=float, default=0.0, help="0 = off; 0.3 = newer emails get a boost")
    ap.add_argument("--ask", action="store_true", help="treat the second argument as a question; the model searches by itself (up to 3 times) and answers")
    ap.add_argument("--before", help="only emails before this date, e.g. 2026-10-20")
    a = ap.parse_args()
    con = db.connect(db.default_path())
    call_model = embed = None; embed_model = os.environ.get("EMBED_MODEL", "text-embedding-3-small")
    totals = None
    if a.rerank or a.ask:
        import run_commitments
        call_model, totals, _ = run_commitments.eval_model()
    if a.mode != "keyword":
        sys.path.insert(0, __import__("run_commitments").eval_dir())
        import config  # noqa: F401  (loads eval/.env so the OpenAI key is set)
        from openai import OpenAI
        client = OpenAI()
        def embed(texts):
            r = client.embeddings.create(model=embed_model, input=texts)
            embed.last_tokens = r.usage.total_tokens
            return [d.embedding for d in r.data]
    if a.ask:
        r = ask_with_search(con, a.contact, a.query, call_model, embed=embed if a.mode != "keyword" else None,
                            embed_model=embed_model, before=a.before, cost_fn=lambda: totals["usd"], budget_usd=0.05)
        for i, q in enumerate(r["searches"], 1):
            print(f"Search {i}: {q}")
        print(f"Stopped: {r['stopped']}\n\nAnswer: {r['answer'] or '(no answer)'}")
        print(f"\nModel calls: {totals['calls']}, cost about ${totals['usd']:.3f}")
        return
    out = search(con, a.contact, a.query, keyword=a.mode in ("keyword", "both"), vector=a.mode in ("vector", "both"),
                 use_rerank=a.rerank, time_weight=a.time_weight, k=a.k, before=a.before, embed=embed, embed_model=embed_model, call_model=call_model)
    print(out["info"])
    for i, r in enumerate(out["results"], 1):
        print(f"{i:2}. {r['sent_at'][:10]}  {r['subject'][:70]}  (email {r['email_id']})")


if __name__ == "__main__":
    _main()
