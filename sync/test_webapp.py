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


def test_contact_objectives_and_instructions_can_be_read_saved_and_suggested():
    drafter = Script(json.dumps({"add": "- Get the budget approved."}), DRAFT)
    c, _ = make_app(drafter=drafter)
    r = c.get("/api/rules?thread_id=gmail:T1").get_json()
    assert r["address"] == "anna@firm.com" and r["objectives"] == "" and r["instructions"] == ""       # nothing set yet
    s = c.post("/api/rules/suggest", json={"thread_id": "gmail:T1", "part": "objectives", "current": "Stay in touch."}).get_json()
    assert s["part"] == "objectives" and s["add"] == "- Get the budget approved."                       # only lines to add, for one part
    assert "Stay in touch." in drafter.calls[-1][1]                                                      # the model sees what you already wrote
    assert c.get("/api/rules?thread_id=gmail:T1").get_json()["objectives"] == ""                       # a suggestion saves nothing
    r = c.post("/api/rules", json={"thread_id": "gmail:T1", "objectives": "Keep the deal warm.", "instructions": "Never promise dates."}).get_json()
    assert r["objectives"] == "Keep the deal warm." and r["instructions"] == "Never promise dates."
    prev = c.get("/api/context?thread_id=gmail:T1").get_json()                                          # rules saved today apply to an email that arrived earlier
    assert next(a for a in prev["audit"] if a["source"] == "contact_rules")["included"] == 1
    c.post("/api/draft", json={"thread_id": "gmail:T1"})                                                # and the next draft's prompt gets both parts
    prompt = drafter.calls[-1][0] + drafter.calls[-1][1]
    assert "OBJECTIVES:\nKeep the deal warm." in prompt and "INSTRUCTIONS:\nNever promise dates." in prompt
    assert drafting.split_rules("Warm, never promise dates.") == ("", "Warm, never promise dates.")      # older rules without headings


def test_global_rules_can_be_read_saved_and_a_writing_style_generated_from_your_sent_emails():
    drafter = Script(DRAFT)
    c, _ = make_app(drafter=drafter, sent=True)
    assert c.get("/api/global-rules").get_json()["text"] == ""
    bad = c.post("/api/global-rules/style", json={"n": 50})                                            # one sent email is too few to describe a style
    assert bad.status_code >= 400 and "too few" in bad.get_json()["error"]
    r = c.post("/api/global-rules", json={"text": "No emojis.\n\nWRITING STYLE:\n- Short."}).get_json()
    assert r["text"].startswith("No emojis.")
    c.post("/api/draft", json={"thread_id": "gmail:T1"})                                               # used in the next draft, also for an email that arrived before today
    prompt = drafter.calls[-1][0] + drafter.calls[-1][1]
    assert "No emojis." in prompt and "WRITING STYLE:" in prompt
    assert drafting._own_text("Thanks, see you then.\n\nOn Mon, Anna wrote:\n> Can you come?") == "Thanks, see you then."


def test_memory_facts_about_a_contact_can_be_read_saved_suggested_and_reach_the_prompt():
    drafter = Script(json.dumps({"add": "- Anna runs the budget process."}), DRAFT)
    c, _ = make_app(drafter=drafter)
    assert c.get("/api/memory?thread_id=gmail:T1").get_json()["facts"] == []
    s = c.post("/api/memory/suggest", json={"thread_id": "gmail:T1", "current": "- Met at the offsite."}).get_json()
    assert s["add"] == "- Anna runs the budget process." and "Met at the offsite." in drafter.calls[-1][1]
    assert c.get("/api/memory?thread_id=gmail:T1").get_json()["facts"] == []                            # a suggestion saves nothing
    r = c.post("/api/memory", json={"thread_id": "gmail:T1", "text": "- Met at the offsite.\n- Anna runs the budget process."}).get_json()
    assert r["facts"] == ["Met at the offsite.", "Anna runs the budget process."]
    r = c.post("/api/memory", json={"thread_id": "gmail:T1", "text": "Anna runs the budget process.\nPrefers short emails."}).get_json()
    assert r["facts"] == ["Anna runs the budget process.", "Prefers short emails."]                     # a removed line is retired, a new one added
    c.post("/api/draft", json={"thread_id": "gmail:T1"})                                                # facts saved today reach a reply to an earlier email
    prompt = drafter.calls[-1][0] + drafter.calls[-1][1]
    assert "- Prefers short emails." in prompt and "Met at the offsite." not in prompt


def test_contact_summary_is_kept_with_the_memory_and_reaches_the_prompt():
    drafter = Script(json.dumps({"add": "She approved the budget in October."}), DRAFT)
    c, _ = make_app(drafter=drafter)
    s = c.post("/api/memory/summary", json={"thread_id": "gmail:T1", "current": "Anna is the finance lead."}).get_json()
    assert s["add"] == "She approved the budget in October." and "Anna is the finance lead." in drafter.calls[-1][1]
    r = c.post("/api/memory", json={"thread_id": "gmail:T1", "text": "- Prefers short emails.", "summary": "Anna is the finance lead.\nShe approved the budget in October."}).get_json()
    assert r["summary"] == "Anna is the finance lead. She approved the budget in October." and r["facts"] == ["Prefers short emails."]
    c.post("/api/draft", json={"thread_id": "gmail:T1"})
    prompt = drafter.calls[-1][0] + drafter.calls[-1][1]
    assert "- Summary: Anna is the finance lead." in prompt and "- Prefers short emails." in prompt
    r = c.post("/api/memory", json={"thread_id": "gmail:T1", "text": "- Prefers short emails.", "summary": ""}).get_json()
    assert r["summary"] == "" and r["facts"] == ["Prefers short emails."]                               # clearing the summary keeps the facts


def test_commitments_can_be_typed_in_edited_and_updated_from_the_emails():
    drafter = Script(DRAFT)
    c, _ = make_app(drafter=drafter)                                    # make_app's commitments model answers: one new commitment, "Send the deck"
    assert c.get("/api/commitments?thread_id=gmail:T1").get_json()["to_them"] == []
    r = c.post("/api/commitments", json={"thread_id": "gmail:T1", "to_them": "- Send the deck by Friday", "to_you": "Confirm the budget"}).get_json()
    import re
    undated = lambda lines: [re.sub(r"^\d{4}-\d{2}-\d{2}  ", "", l) for l in lines]       # each line is shown with the date it was made
    assert all(re.match(r"^\d{4}-\d{2}-\d{2}  ", l) for l in r["to_them"] + r["to_you"])
    assert undated(r["to_them"]) == ["Send the deck by Friday"] and undated(r["to_you"]) == ["Confirm the budget"]
    c.post("/api/draft", json={"thread_id": "gmail:T1"})                # typed in today, used for a reply to an earlier email
    prompt = drafter.calls[-1][0] + drafter.calls[-1][1]
    assert "(you owe) Send the deck by Friday" in prompt and "(they owe you) Confirm the budget" in prompt
    r = c.post("/api/commitments", json={"thread_id": "gmail:T1", "to_them": "", "to_you": r["to_you"][0]}).get_json()   # saved back with its date
    assert r["to_them"] == [] and undated(r["to_you"]) == ["Confirm the budget"]  # a deleted line is closed, a kept line is kept once
    assert [(d["text"], d["side"], d["how"]) for d in r["done"]] == [("Send the deck by Friday", "to them", "removed")]   # and it is in the log
    u = c.post("/api/commitments/update", json={"thread_id": "gmail:T1"}).get_json()
    assert u["stats"]["emails_read"] >= 1 and "to_you" in u               # the reader ran over the contact's emails


def test_commitments_are_updated_before_a_draft_only_when_switched_on_and_only_when_emails_are_new():
    drafter = Script(DRAFT, DRAFT, DRAFT)
    c, _ = make_app(drafter=drafter)
    r = c.post("/api/draft", json={"thread_id": "gmail:T1"}).get_json()
    assert r["commitments_update"] is None                                                          # switched off: nothing is read
    r = c.post("/api/draft", json={"thread_id": "gmail:T1", "new_chat": True, "auto_commitments": True}).get_json()
    assert r["commitments_update"]["emails_read"] == 1 and r["commitments_update"]["model_calls"] == 1   # switched on: the new email is read first
    r = c.post("/api/draft", json={"thread_id": "gmail:T1", "new_chat": True, "auto_commitments": True}).get_json()
    assert r["commitments_update"] is None                                                          # nothing new since: no call


def test_an_expensive_commitments_update_never_blocks_the_draft():
    """Found Nov 22 on the demo mailbox: reading a long history used the draft's whole cost limit, and no draft was written."""
    import drafting
    path = os.path.join(tempfile.mkdtemp(), "w.db")
    con = db.connect(path)
    db.add_email(con, "gmail", "1", "2026-10-20T10:00:00", "anna@firm.com", to=ME, subject="Budget", body="Can you send the deck by Friday?", thread_id="gmail:T1", names={"anna@firm.com": "Anna"})
    con.close()
    def ctx_factory(con):
        c = make(con, Script(DRAFT), Script({"edits": []}))
        c.models.roles["commitments"]["call"] = Script({"new": [], "resolved": []}, usd=0.20)      # one reading call costs more than a whole draft may
        return c
    c = webapp.create_app(path, ctx_factory, lambda: FakeGmail(), ME).test_client()
    resp = c.post("/api/draft", json={"thread_id": "gmail:T1", "auto_commitments": True})
    r = resp.get_json()
    assert resp.status_code == 200 and r.get("body") == DRAFT, r                                         # the draft is written anyway


def test_a_file_can_be_uploaded_for_a_contact_listed_used_in_the_prompt_and_removed():
    import io
    drafter = Script(DRAFT, DRAFT)
    c, _ = make_app(drafter=drafter)
    assert c.get("/api/uploads?thread_id=gmail:T1").get_json()["files"] == []
    r = c.post("/api/uploads", data={"thread_id": "gmail:T1", "file": (io.BytesIO(b"The budget ceiling is 40,000 euro."), "brief.txt")}, content_type="multipart/form-data").get_json()
    assert [f["filename"] for f in r["files"]] == ["brief.txt"]
    c.post("/api/draft", json={"thread_id": "gmail:T1"})                                           # uploaded today, used for a reply to an earlier email
    assert "The budget ceiling is 40,000 euro." in drafter.calls[-1][0] + drafter.calls[-1][1]
    bad = c.post("/api/uploads", data={"thread_id": "gmail:T1", "file": (io.BytesIO(b"x"), "photo.png")}, content_type="multipart/form-data")
    assert bad.status_code >= 400 and "Unsupported file type" in bad.get_json()["error"]
    r = c.post("/api/uploads/remove", json={"thread_id": "gmail:T1", "id": r["files"][0]["id"]}).get_json()
    assert r["files"] == []


def test_observability_page_lists_requests_and_shows_every_step():
    """The page the TA asked for: a list of draft requests, and for one request every step with its status and the lists behind the counts."""
    c, gm = make_app(extra_emails=3)
    assert c.get("/api/traces").get_json()["traces"] == []                      # nothing logged before the first draft
    page = c.get("/observability").get_data(as_text=True)
    assert "Observability" in page and "/api/traces" in page
    assert 'href="/observability"' in c.get("/").get_data(as_text=True)          # the mailbox links to it
    r = c.post("/api/draft", json={"thread_id": "gmail:T1", "request": ""}).get_json()
    c.post("/api/revise", json={"draft_id": r["draft_id"], "request": "shorter"})
    rows = c.get("/api/traces").get_json()["traces"]
    assert [x["kind"] for x in rows] == ["change request", "new draft"]          # newest first
    first = rows[1]
    assert first["status"] == "ok" and first["contact"] == "anna@firm.com" and first["subject"] == "Budget" and first["draft_id"] == r["draft_id"]
    assert first["model_calls"] == 2 and first["cost_usd"] > 0
    d = c.get("/api/traces/" + first["trace_id"]).get_json()
    steps = {s["step"]: s for s in d["steps"]}
    assert [s["step"] for s in d["steps"]][0] == "request" and [s["step"] for s in d["steps"]][-1] == "output"
    assert all(s["status"] in ("ok", "skipped", "failed") and s["label"] for s in d["steps"])
    assert steps["retrieval"]["status"] == "skipped" and steps["retrieval"]["why"]   # no search in this test app, and the page says so
    thread = next(a for a in steps["context"]["sections"] if a["source"] == "thread")
    assert thread["included"] == 3 and len(thread["items"]) == 3 and all(i["title"] for i in thread["items"])   # the emails are listed, not only counted
    assert c.get("/api/traces/does-not-exist").status_code == 400


def test_observability_names_the_emails_the_search_found_and_marks_a_failed_request():
    import json as _json
    c, gm = make_app(extra_emails=2)
    r = c.post("/api/draft", json={"thread_id": "gmail:T1", "request": ""}).get_json()
    tid = c.get("/api/traces").get_json()["traces"][0]["trace_id"]
    path = c.application.config["DB_PATH"]
    con = db.connect(path)
    con.execute("UPDATE trace_steps SET detail=? WHERE trace_id=? AND step='retrieval'", (_json.dumps({"ran": True, "emails_found": 2, "email_ids": [2, 3]}), tid))
    db.add_trace_step(con, "failedtrace01", "request", 0, {"kind": "new draft", "contact": "anna@firm.com"})
    db.add_trace_step(con, "failedtrace01", "error", 12, {"message": "The model did not answer."})
    con.commit(); con.close()
    d = c.get("/api/traces/" + tid).get_json()
    found = next(s for s in d["steps"] if s["step"] == "retrieval")
    assert found["status"] == "ok" and [e["subject"] for e in found["emails"]] == ["Budget", "Budget"] and all(e["date"] and e["sender"] for e in found["emails"])
    rows = {x["trace_id"]: x for x in c.get("/api/traces").get_json()["traces"]}
    assert rows["failedtrace01"]["status"] == "failed" and rows["failedtrace01"]["draft_id"] is None
    bad = c.get("/api/traces/failedtrace01").get_json()
    assert bad["steps"][-1]["status"] == "failed" and bad["steps"][-1]["why"] == "The model did not answer."

