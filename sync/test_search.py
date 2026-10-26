import json, db, search as s

ME = "me@x.com"
SYN = {"bill": "invoice", "payment": "invoice", "cost": "price", "fee": "price"}   # a tiny stand-in for "meaning"


class FakeEmbed:
    """Bag-of-words vectors where synonyms share a slot, so reworded emails land close together."""
    def __init__(self): self.calls = 0; self.texts = 0; self.last_tokens = 10
    def __call__(self, texts):
        self.calls += 1; self.texts += len(texts)
        out = []
        for t in texts:
            v = [0.0] * 64
            for w in s.tokens(t):
                v[sum(map(ord, SYN.get(w, w))) % 64] += 1
            out.append(v)
        return out


class Fake:
    def __init__(self, *answers): self.answers, self.calls = list(answers), []
    def __call__(self, system, user):
        self.calls.append((system, user)); a = self.answers.pop(0)
        return a if isinstance(a, str) else json.dumps(a)


def setup():
    con = db.connect()
    db.add_contact(con, "anna@firm.com", "Anna", status="active")
    db.add_contact(con, "bob@other.com", "Bob", status="active")
    e = {}
    e["inv"] = db.add_email(con, "gmail", "1", "2026-01-01T10:00:00", "anna@firm.com", to=[ME], subject="Invoice March", body="Please find the invoice for March attached.")
    e["lunch"] = db.add_email(con, "gmail", "2", "2026-01-02T10:00:00", ME, to=["anna@firm.com"], subject="Lunch", body="Lunch on Thursday at noon?")
    e["bill"] = db.add_email(con, "gmail", "3", "2026-01-03T10:00:00", "anna@firm.com", to=[ME], subject="Your bill", body="The payment is due next week.")
    e["late"] = db.add_email(con, "gmail", "4", "2026-03-01T10:00:00", "anna@firm.com", to=[ME], subject="Invoice April", body="Another invoice.")
    e["bob"] = db.add_email(con, "gmail", "5", "2026-01-04T10:00:00", "bob@other.com", to=[ME], subject="Invoice", body="Bob's invoice, invoice, invoice.")
    return con, e


def test_keyword_finds_words_in_this_contacts_pool_before_the_cutoff():
    con, e = setup()
    r = s.search_keyword(con, "anna@firm.com", "invoice for March")
    assert [x["email_id"] for x in r][0] == e["inv"]                      # best match first
    assert e["bob"] not in [x["email_id"] for x in r]                    # another contact's email never comes back
    assert e["late"] in [x["email_id"] for x in r]
    r = s.search_keyword(con, "anna@firm.com", "invoice", before="2026-02-01T00:00:00")
    assert e["late"] not in [x["email_id"] for x in r]                    # no peeking
    assert s.search_keyword(con, "anna@firm.com", "zebra") == []
    assert s.search_keyword(con, "anna@firm.com", "the and of") == []     # only stop words
    assert len(s.search_keyword(con, "anna@firm.com", "invoice", k=1)) == 1


def test_vector_finds_reworded_email_embeds_once_and_respects_cutoff():
    con, e = setup()
    emb = FakeEmbed()
    kw = s.search_keyword(con, "anna@firm.com", "bill")
    assert [x["email_id"] for x in kw] == [e["bill"]]                     # keyword only sees the exact word
    r = s.search_vector(con, "anna@firm.com", "invoice payment", emb, "fake", k=10, before="2026-02-01T00:00:00")
    ids = [x["email_id"] for x in r]
    assert set(ids[:2]) == {e["inv"], e["bill"]}                          # the reworded 'bill' email is near the top
    assert e["late"] not in ids and e["bob"] not in ids
    n = emb.texts
    s.search_vector(con, "anna@firm.com", "lunch", emb, "fake", before="2026-02-01T00:00:00")
    assert emb.texts == n + 1                                             # only the new query was embedded
    assert con.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 3
    assert con.execute("SELECT COUNT(*) FROM request_log WHERE kind='embed'").fetchone()[0] >= 1
    s.search_vector(con, "anna@firm.com", "x", emb, "other-model", before="2026-02-01T00:00:00")
    assert con.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 6   # a different model gets its own vectors


def test_merge_keeps_top_of_either_list():
    a = [{"email_id": 1, "sent_at": "d", "subject": "s"}, {"email_id": 2, "sent_at": "d", "subject": "s"}]
    b = [{"email_id": 3, "sent_at": "d", "subject": "s"}, {"email_id": 2, "sent_at": "d", "subject": "s"}]
    m = s.merge_ranked([a, b])
    assert m[0]["email_id"] == 2 and {x["email_id"] for x in m} == {1, 2, 3}


def test_rerank_orders_and_survives_bad_answers():
    con, e = setup()
    cands = s.search_keyword(con, "anna@firm.com", "invoice")
    ids = [c["email_id"] for c in cands]
    m = Fake({"order": list(reversed(ids))})
    out, st = s.rerank(con, cands, "q", m)
    assert [c["email_id"] for c in out] == list(reversed(ids)) and st["model_calls"] == 1 and len(m.calls) == 1
    m = Fake({"order": [ids[1], 999, ids[1]]})                             # invented and repeated ids
    out, st = s.rerank(con, cands, "q", m)
    assert [c["email_id"] for c in out][0] == ids[1] and sorted(c["email_id"] for c in out) == sorted(ids)
    assert st["invalid"] == 2 and st["left_out"] == len(ids) - 1
    m = Fake("not json", "still not json")                                 # fails twice: old order kept
    out, st = s.rerank(con, cands, "q", m)
    assert [c["email_id"] for c in out] == ids and st["failed"]
    m = Fake()
    out, st = s.rerank(con, cands[:1], "q", m)                             # nothing to re-order: no model call
    assert len(out) == 1 and st["model_calls"] == 0 and m.calls == []


def test_search_switches_and_budget():
    con, e = setup()
    emb, m = FakeEmbed(), Fake({"order": []})
    r = s.search(con, "anna@firm.com", "invoice", vector=False)
    assert r["info"]["pool"] == 4 and emb.calls == 0 and r["info"]["rerank"] is None
    r = s.search(con, "anna@firm.com", "invoice payment", embed=emb, embed_model="fake")
    assert emb.calls >= 1 and e["bill"] in [x["email_id"] for x in r["results"]]
    r = s.search(con, "anna@firm.com", "invoice", vector=False, use_rerank=True, call_model=m)
    assert len(m.calls) == 1 and r["info"]["rerank"]["model_calls"] == 1
    r = s.search(con, "anna@firm.com", "invoice", vector=False, max_chars=40)
    assert len(r["results"]) == 1                                          # always at least one, then the length budget cuts
    for bad in (dict(vector=True), dict(vector=False, use_rerank=True), dict(keyword=False, vector=False)):
        try:
            s.search(con, "anna@firm.com", "invoice", **bad); assert False
        except ValueError:
            pass


def test_search_as_a_tool_stops_at_limit_and_cost_cap():
    hits = lambda q: [{"email_id": 1, "sent_at": "2026-01-01T00:00:00", "subject": "Invoice", "snippet": "x"}]
    m = Fake({"search": "a"}, {"answer": "done"})
    r = s.answer_with_search(m, "task", hits)
    assert r == {"answer": "done", "searches": ["a"], "stopped": "answered"} and "Search 1: a" in m.calls[1][1]
    m = Fake({"search": "a"}, {"search": "b"}, {"search": "c"}, {"answer": "forced"})     # 3 searches, then must answer
    r = s.answer_with_search(m, "task", hits)
    assert r["searches"] == ["a", "b", "c"] and r["stopped"] == "search_limit" and r["answer"] == "forced"
    assert "may not search any more" in m.calls[3][0] and "may not search any more" not in m.calls[2][0]
    m = Fake({"search": "a"}, {"search": "b"}, {"search": "c"}, {"search": "d"})           # still searching: stopped, no answer
    r = s.answer_with_search(m, "task", hits)
    assert r["answer"] == "" and len(r["searches"]) == 3 and r["stopped"] == "search_limit"
    spent = [0.0]
    def cost(): return spent[0]
    def hits_cost(q): spent[0] += 0.03; return hits(q)
    m = Fake({"search": "a"}, {"search": "b"}, {"answer": "cheap"})
    r = s.answer_with_search(m, "task", hits_cost, budget_usd=0.05, cost_fn=cost)
    assert r["stopped"] == "cost_cap" and r["answer"] == "cheap" and r["searches"] == ["a", "b"]


def test_ask_with_search_end_to_end_with_stand_ins():
    con, e = setup()
    seen = []
    m = Fake({"search": "invoice March"}, {"answer": "It was attached on 1 Jan."})
    r = s.ask_with_search(con, "anna@firm.com", "When did she send the March invoice?", m, before="2026-02-01T00:00:00")
    assert r["searches"] == ["invoice March"] and r["answer"].startswith("It was attached") and r["stopped"] == "answered"
    assert "Invoice March" in m.calls[1][1] and "Bob" not in m.calls[1][1]       # results come from this contact's emails only
    assert "April" not in m.calls[1][1]                                           # nothing after the cutoff
    emb = FakeEmbed()
    m = Fake({"search": "payment"}, {"answer": "ok"})
    r = s.ask_with_search(con, "anna@firm.com", "q", m, embed=emb, embed_model="fake")
    assert emb.calls >= 1 and "Your bill" in m.calls[1][1]                       # meaning search finds the reworded email


def test_time_weight_prefers_newer_with_same_match_and_zero_changes_nothing():
    con = db.connect()
    db.add_contact(con, "anna@firm.com", "Anna", status="active")
    old = db.add_email(con, "gmail", "1", "2025-01-01T10:00:00", "anna@firm.com", to=[ME], subject="Budget", body="budget numbers")
    new = db.add_email(con, "gmail", "2", "2026-01-01T10:00:00", "anna@firm.com", to=[ME], subject="Budget", body="budget numbers")
    r = s.search(con, "anna@firm.com", "budget", vector=False, before="2026-02-01T00:00:00")
    assert [x["email_id"] for x in r["results"]] == [old, new]                   # equal match, off: older first (tie rule)
    r = s.search(con, "anna@firm.com", "budget", vector=False, before="2026-02-01T00:00:00", time_weight=0.3)
    assert [x["email_id"] for x in r["results"]] == [new, old]                   # equal match, on: newer first
    strong = [{"email_id": 1, "sent_at": "2025-01-01T00:00:00", "subject": "x", "score": 10.0},
              {"email_id": 2, "sent_at": "2026-01-01T00:00:00", "subject": "x", "score": 5.0}]
    out = s.apply_time_weight(strong, "2026-01-02T00:00:00", weight=0.3)
    assert out[0]["email_id"] == 1                                               # a much better old match still wins
    assert s.apply_time_weight(strong, "2026-01-02T00:00:00", weight=0) == strong
    assert out[1]["score"] > 5.0 * 0.95                                          # barely decayed: one day old


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)


def test_a_short_history_is_sent_whole_with_no_search_and_no_model_call():
    con, e = setup()
    fake = Fake()
    out = s.search(con, "anna@firm.com", "invoice", keyword=True, vector=False, use_rerank=True, call_model=fake, skip_if_fits=True)
    ids = [r["email_id"] for r in out["results"]]
    assert set(ids) == {e["inv"], e["lunch"], e["bill"], e["late"]} and ids[0] == e["late"]   # all of Anna's emails, newest first, none of Bob's
    assert out["info"]["skipped"] and fake.calls == []


def test_a_long_history_is_still_searched():
    con, e = setup()
    for i in range(30):   # 30 long emails: too much for the prompt
        db.add_email(con, "gmail", f"9{i}", f"2026-02-{i + 1:02d}T10:00:00", "anna@firm.com", to=[ME], subject="Long", body="word " * 1000)
    out = s.search(con, "anna@firm.com", "invoice", keyword=True, vector=False, skip_if_fits=True)
    assert "skipped" not in out["info"]
