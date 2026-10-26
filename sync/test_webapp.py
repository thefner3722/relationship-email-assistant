import os, tempfile, json
import db, drafting, webapp
from test_drafting import Script, make, DRAFT
from test_review import FakeGmail

ME = ["me@x.com"]


def make_app(drafter=None, critic=None, gmail=None, html=None, extra_emails=0, automated=False, sent=False, labels=False):
    path = os.path.join(tempfile.mkdtemp(), "w.db")
    con = db.connect(path)
    db.add_email(con, "gmail", "1", "2026-10-20T10:00:00", "anna@firm.com", to=ME, subject="Budget", body="Can you send the deck by Friday?", thread_id="gmail:T1", names={"anna@firm.com": "Anna"})
    if html:
        db.set_email_html(con, "gmail", "1", html)
    for i in range(extra_emails):                                  # earlier emails in the same thread
        db.add_email(con, "gmail", f"old{i}", f"2026-10-1{i}T09:00:00", "anna@firm.com", to=ME, subject="Budget", body=f"Older message number {i}. " + "filler " * 200, thread_id="gmail:T1", names={"anna@firm.com": "Anna"})
    if automated:
        db.add_email(con, "gmail", "9", "2026-10-19T08:00:00", "noreply@bolt.eu", to=ME, subject="Your Bolt receipt", body="Thanks for riding.", thread_id="gmail:T2", names={"noreply@bolt.eu": "Bolt"})
    if sent:
        db.add_email(con, "gmail", "s1", "2026-10-18T08:00:00", "me@x.com", to=["bob@firm.com"], subject="Intro", body="Nice to meet you.", thread_id="gmail:T3", names={"bob@firm.com": "Bob"})
    if labels:
        db.set_labels(con, [{"id": "INBOX", "name": "Inbox", "type": "system"}, {"id": "SENT", "name": "Sent", "type": "system"}, {"id": "TRASH", "name": "Trash", "type": "system"},
                            {"id": "Label_1", "name": "Career", "type": "user"}, {"id": "Label_2", "name": "Career/Offers", "type": "user"}, {"id": "Label_3", "name": "Applications", "type": "user"}])
        db.add_email_labels(con, "gmail", "1", ["INBOX", "Label_1"])
        if sent:
            db.add_email_labels(con, "gmail", "s1", ["SENT", "Label_2"])
    con.close()
    drafter = drafter or Script(DRAFT, "Hi Anna, deck coming. Thomas")
    critic = critic or Script({"edits": []}, {"edits": [{"find": "deck coming", "replace": "the deck is attached", "reason": "exact"}]})
    commit = Script({"new": ["Send the deck"], "fulfilled": []})
    def ctx_factory(con):
        c = make(con, drafter, critic); c.models.roles["commitments"]["call"] = commit; return c
    gm = gmail or FakeGmail()
    return webapp.create_app(path, ctx_factory, lambda: gm, ME).test_client(), gm


def test_page_and_inbox_and_whole_flow():
    c, gm = make_app()
    page = c.get("/").get_data(as_text=True)
    assert "Never sends" in page and "Save draft to Gmail" in page and "Edit with assistant" in page and "Context" in page
    rows = c.get("/api/inbox?days=9999").get_json()
    assert rows[0]["thread_id"] == "gmail:T1" and rows[0]["drafts"] == 0
    r = c.post("/api/draft", json={"thread_id": "gmail:T1", "request": ""}).get_json()
    assert r["body"] == DRAFT and r["version"] == 1
    v = c.get("/api/thread/gmail%3AT1").get_json()
    assert len(v["emails"]) == 1 and v["drafts"][0]["content"] == DRAFT and v["pending_edits"] == []
    r2 = c.post("/api/revise", json={"draft_id": r["draft_id"], "request": "shorter"}).get_json()
    assert r2["version"] == 2 and len(r2["pending_edits"]) == 1
    v = c.get("/api/thread/gmail%3AT1").get_json()
    assert "<del>deck coming</del><ins>the deck is attached</ins>" in v["drafts"][-1]["markup_html"]
    a = c.post("/api/accept", json={"draft_id": r2["draft_id"], "only": [0]}).get_json()
    assert a["body"] == "Hi Anna, the deck is attached. Thomas"
    e = c.post("/api/edit", json={"draft_id": a["draft_id"], "body": a["body"] + " Cheers"}).get_json()
    assert e["version"] == 4
    au = c.get(f"/api/audit/{e['draft_id']}").get_json()["text"]
    assert "Context audit" in au
    assert gm.created == []                                                        # nothing in Gmail so far
    ap = c.post("/api/approve", json={"draft_id": e["draft_id"]}).get_json()
    assert ap["gmail_draft_id"] == "r1" and len(gm.created) == 1
    v = c.get("/api/thread/gmail%3AT1").get_json()
    assert v["drafts"][-1]["approved"] and v["drafts"][-1]["gmail_draft_id"] == "r1"
    assert c.get("/api/inbox?days=9999").get_json()[0]["approved"] is True


def test_own_draft_ask_and_context():
    c, gm = make_app(drafter=Script("It is ok. Did not answer the delivery date.", DRAFT),
                     critic=Script({"edits": [{"find": "deck coming", "replace": "the deck is attached", "reason": "exact"}]}))
    ctx0 = c.get("/api/context?thread_id=gmail:T1").get_json()
    assert ctx0["preview"] is True and any(a["source"] == "thread" for a in ctx0["audit"])
    a = c.post("/api/ask", json={"thread_id": "gmail:T1", "question": "Did I answer everything?"}).get_json()
    assert "Did not answer" in a["answer"]
    assert c.post("/api/ask", json={"thread_id": "gmail:T1", "question": " "}).status_code == 400
    o = c.post("/api/own", json={"thread_id": "gmail:T1", "body": "Hi Anna, deck coming. Thomas"}).get_json()
    assert o["version"] == 1 and o["body"].startswith("Hi Anna") and len(o["pending_edits"]) == 1       # critic proposes, nothing applied
    v = c.get("/api/thread/gmail%3AT1").get_json()
    assert v["drafts"][0]["by"] == "you" and v["drafts"][0]["content"] == "Hi Anna, deck coming. Thomas"
    assert [m["role"] for m in v["chat"]] == ["user", "assistant", "draft"]
    cx = c.get(f"/api/context?draft_id={o['draft_id']}").get_json()
    assert cx["preview"] is False and all("items" in x for x in cx["audit"])
    inc = next(x for x in cx["audit"] if x["source"] == "incoming")["items"][0]
    assert inc["title"] == "Budget" and inc["email"] and inc["in"] and "deck" in inc["text"]
    assert c.post("/api/own", json={"thread_id": "gmail:T1", "body": "again"}).status_code == 400       # already has a draft
    assert gm.created == []


def test_thread_view_carries_html():
    c, gm = make_app(html="<p><b>Bold</b> hello</p>")
    v = c.get("/api/thread/gmail%3AT1").get_json()
    assert v["emails"][0]["html"] == "<p><b>Bold</b> hello</p>"
    c2, _ = make_app()
    assert c2.get("/api/thread/gmail%3AT1").get_json()["emails"][0]["html"] is None


def test_errors_are_visible_not_crashes():
    c, gm = make_app()
    r = c.post("/api/revise", json={"draft_id": 99, "request": "x"})
    assert r.status_code == 400 and "does not exist" in r.get_json()["error"]
    r = c.post("/api/draft", json={"thread_id": "gmail:nope"})
    assert r.status_code == 400 and "no email from someone else" in r.get_json()["error"]
    assert c.post("/api/approve", json={"draft_id": 1}).status_code == 400
    assert c.get("/nothing-here").status_code == 404
    c2, _ = make_app(drafter=Script("", "I'm sorry, but I can't help with that."))
    r = c2.post("/api/draft", json={"thread_id": "gmail:T1"})
    assert r.status_code == 400 and "No draft was saved" in r.get_json()["error"]
    c3, _ = make_app(gmail=FakeGmail(fail=True))
    d = c3.post("/api/draft", json={"thread_id": "gmail:T1"}).get_json()
    r = c3.post("/api/approve", json={"draft_id": d["draft_id"]})
    assert r.status_code == 400 and "nothing was saved" in r.get_json()["error"]
    assert c3.get("/api/thread/gmail%3AT1").get_json()["drafts"][-1]["approved"] is False


def test_there_is_no_way_to_send_from_the_web_app():
    c, _ = make_app()
    routes = [str(r) for r in c.application.url_map.iter_rules()]
    assert not any("send" in r.lower() for r in routes), routes
    assert c.post("/api/send", json={}).status_code == 404


def test_threads_are_like_mail_folders():
    c, gm = make_app(automated=True, sent=True)
    rows = {r["thread_id"]: r for r in c.get("/api/threads?days=9999").get_json()}
    assert set(rows) == {"gmail:T1", "gmail:T2", "gmail:T3"}
    assert rows["gmail:T1"]["has_theirs"] and not rows["gmail:T1"]["has_mine"] and not rows["gmail:T1"]["automated"]
    assert rows["gmail:T3"]["has_mine"] and not rows["gmail:T3"]["has_theirs"] and "bob@firm.com" in rows["gmail:T3"]["other"]   # a sent thread shows who it went to
    assert rows["gmail:T2"]["automated"]                                                                                       # the receipt is flagged as automated


def test_labels_become_folders():
    c, gm = make_app(sent=True, labels=True)
    labs = {l["id"]: l["name"] for l in c.get("/api/labels").get_json()}
    assert labs["Label_2"] == "Career/Offers" and labs["INBOX"] == "Inbox"
    rows = {r["thread_id"]: r for r in c.get("/api/threads?days=9999").get_json()}
    assert rows["gmail:T1"]["labels"] == ["INBOX", "Label_1"] or set(rows["gmail:T1"]["labels"]) == {"INBOX", "Label_1"}
    assert set(rows["gmail:T3"]["labels"]) == {"SENT", "Label_2"}


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)


def test_a_change_request_starts_from_the_text_in_your_reply_box():
    c, gm = make_app()
    r = c.post("/api/draft", json={"thread_id": "gmail:T1", "request": ""}).get_json()
    mine = r["body"].replace("Thomas", "Kind regards, Thomas")
    r2 = c.post("/api/revise", json={"draft_id": r["draft_id"], "request": "shorter", "current_text": mine}).get_json()
    v = c.get("/api/thread/gmail%3AT1").get_json()["drafts"]
    assert [d["content"] for d in v][:2] == [r["body"], mine]          # your unsaved edit became its own version first
    assert v[1]["author"] in ("user", "you") if "author" in v[1] else True
    assert len(v) == 3 and r2["version"] == 3                          # then the change request made version 3
    n = len(v)
    c.post("/api/ask", json={"thread_id": "gmail:T1", "question": "did I answer everything?", "current_text": mine + " P.S."})
    assert len(c.get("/api/thread/gmail%3AT1").get_json()["drafts"]) == n    # a question writes no draft


def test_the_assistant_rates_each_edit_without_writing_to_the_chat():
    rating = '{"edits":[{"n":1,"importance":"high","why":"Changes what you promise."},{"n":2,"importance":"low","why":"Wording only."}]}'
    c, gm = make_app(drafter=Script(DRAFT, rating))
    r = c.post("/api/draft", json={"thread_id": "gmail:T1", "request": ""}).get_json()
    before = len(c.get("/api/thread/gmail%3AT1").get_json()["chat"])
    e = c.post("/api/explain", json={"draft_id": r["draft_id"], "edits": [{"n": 1, "old": "a", "new": "b"}, {"n": 2, "old": "c", "new": "d"}]}).get_json()
    assert [(x["n"], x["importance"]) for x in e["edits"]] == [(1, "high"), (2, "low")] and "promise" in e["edits"][0]["why"]
    assert len(c.get("/api/thread/gmail%3AT1").get_json()["chat"]) == before          # nothing added to the chat
    assert c.post("/api/explain", json={"draft_id": r["draft_id"], "edits": []}).status_code == 400


def test_you_can_discuss_one_edit_and_get_new_wording_for_just_that_edit():
    reply = '{"answer":"I can soften it.","replacement":"it would be great if the deck could come"}'
    c, gm = make_app(drafter=Script(DRAFT, reply))
    r = c.post("/api/draft", json={"thread_id": "gmail:T1", "request": ""}).get_json()
    before = len(c.get("/api/thread/gmail%3AT1").get_json()["chat"])
    d = c.post("/api/discuss", json={"draft_id": r["draft_id"], "edit": {"old": "the deck is attached", "new": "the deck is coming"}, "request": "make this softer", "history": []}).get_json()
    assert d["answer"] == "I can soften it." and d["replacement"].startswith("it would be great")
    assert len(c.get("/api/thread/gmail%3AT1").get_json()["chat"]) == before
    assert c.post("/api/discuss", json={"draft_id": r["draft_id"], "edit": {}, "request": ""}).status_code == 400
