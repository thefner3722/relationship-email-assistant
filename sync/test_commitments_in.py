import json, db, contacts_in, commitments_in as c

ME = ["me@x.com"]

def setup():
    con = db.connect()
    cid = db.add_contact(con, "anna@firm.com", "Anna", status="active")
    e1 = db.add_email(con, "gmail", "1", "2026-01-01T10:00:00", "anna@firm.com", to=ME, subject="Deck", body="I will send the deck on Friday.")
    e2 = db.add_email(con, "gmail", "2", "2026-01-02T10:00:00", "me@x.com", to=["anna@firm.com"], subject="Re: Deck", body="Great. I'll book the room.")
    return con, cid, e1, e2

class Fake:
    def __init__(self, *answers): self.answers, self.calls = list(answers), []
    def __call__(self, system, user):
        self.calls.append((system, user)); a = self.answers.pop(0)
        return a if isinstance(a, str) else json.dumps(a)

def test_first_read_then_only_new():
    con, cid, e1, e2 = setup()
    m = Fake({"new": [{"text": "Anna sends the deck Friday", "direction": "owed_to_me", "email_id": e1},
                      {"text": "Book the room", "direction": "owed_by_me", "email_id": e2},
                      {"text": "bad email id", "direction": "owed_by_me", "email_id": 999},
                      {"text": "bad direction", "direction": "x", "email_id": e1}],
              "resolved": [{"commitment_id": 77, "email_id": e1}]})
    s = c.check_contact(con, cid, m, ME)
    assert (s["emails_read"], s["added"], s["dropped"], s["model_calls"]) == (2, 2, 3, 1), s
    assert "FROM CONTACT" in m.calls[0][1] and "FROM YOU" in m.calls[0][1]
    assert db.commitments_marker(con, cid) == "2026-01-02T10:00:00"
    rows = db.commitments_as_of(con, cid, "2027-01-01T00:00:00")
    assert [(r["direction"], r["opened_email_id"]) for r in rows] == [("owed_to_me", e1), ("owed_by_me", e2)]
    s = c.check_contact(con, cid, m, ME)                 # nothing new: no model call
    assert s["model_calls"] == 0 and len(m.calls) == 1
    e3 = db.add_email(con, "gmail", "3", "2026-01-05T10:00:00", "anna@firm.com", to=ME, subject="Deck", body="Deck attached.")
    first = rows[0]["id"]
    m2 = Fake({"new": [], "resolved": [{"commitment_id": first, "email_id": e3}]})
    s = c.check_contact(con, cid, m2, ME)
    assert (s["emails_read"], s["resolved"]) == (1, 1) and "[%d]" % first in m2.calls[0][1]
    assert [r["status"] for r in db.commitments_as_of(con, cid, "2027-01-01T00:00:00")] == ["resolved", "open"]
    assert [r["status"] for r in db.commitments_as_of(con, cid, "2026-01-04T00:00:00")] == ["open", "open"]   # no peeking

def test_full_reread_and_retry():
    con, cid, e1, e2 = setup()
    m = Fake("sorry, here you go", {"new": [], "resolved": []})        # first answer is not JSON -> retried once
    c.check_contact(con, cid, m, ME)
    assert len(m.calls) == 2
    db.reset_commitments_marker(con, cid)
    m = Fake({"new": [], "resolved": []})
    assert c.check_contact(con, cid, m, ME)["emails_read"] == 2
    try:
        c.check_contact(con, cid, Fake("no", "still no"), ME) if db.reset_commitments_marker(con, cid) is None else None
        assert False
    except c.ModelError:
        pass
    assert db.commitments_marker(con, cid) is None                      # failed read leaves the marker alone

def test_same_timestamp_not_split():
    con = db.connect(); cid = db.add_contact(con, "a@f.com", "A", status="active")
    for i in range(c.BATCH + 3):
        db.add_email(con, "gmail", str(i), "2026-02-01T10:00:00", "a@f.com", to=ME, body="x")
    m = Fake({"new": [], "resolved": []})
    assert c.check_contact(con, cid, m, ME)["model_calls"] == 1

def test_critic_and_confirm_unedited():
    con, cid, e1, e2 = setup()
    open_id = db.add_commitment(con, cid, "Send Anna the numbers", opened_email_id=e1, direction="owed_by_me")
    sess = db.start_session(con, cid)
    d, _ = db.save_draft(con, sess, "assistant", "Numbers attached. I'll call you Monday.")
    m = Fake({"new": ["Call Anna on Monday"], "fulfilled": [open_id, 555]})
    s = c.check_draft(con, cid, d, m)
    assert (s["added"], s["pending"], s["dropped"]) == (1, 1, 1), s
    rows = {r["text"]: r for r in db.commitments_as_of(con, cid, "9999-01-01T00:00:00")}
    assert rows["Send Anna the numbers"]["status"] == "pending"
    sent = db.add_email(con, "gmail", "s1", "2099-01-01T00:00:00", "me@x.com", to=["anna@firm.com"], body="Numbers attached. I'll call you Monday.")
    s = c.confirm_sent(con, cid, d, sent, Fake())
    assert s == {"confirmed": 2, "undone": 0, "model_calls": 0}, s
    rows = {r["text"]: r for r in db.commitments_as_of(con, cid, "9999-12-31T00:00:00")}
    assert rows["Send Anna the numbers"]["status"] == "resolved" and rows["Send Anna the numbers"]["resolved_email_id"] == sent
    assert rows["Call Anna on Monday"]["opened_email_id"] == sent and rows["Call Anna on Monday"]["opened_chat_message_id"] is None

def test_confirm_sent_edited():
    con, cid, e1, e2 = setup()
    open_id = db.add_commitment(con, cid, "Send Anna the numbers", opened_email_id=e1, direction="owed_by_me")
    sess = db.start_session(con, cid)
    d, _ = db.save_draft(con, sess, "assistant", "Numbers attached. I'll call you Monday.")
    c.check_draft(con, cid, d, Fake({"new": ["Call Anna on Monday"], "fulfilled": [open_id]}))
    sent = db.add_email(con, "gmail", "s2", "2099-01-01T00:00:00", "me@x.com", to=["anna@firm.com"], body="Hi, no numbers yet.")
    new_id = [r["id"] for r in db.commitments_as_of(con, cid, "9999-01-01") if r["text"].startswith("Call")][0]
    s = c.confirm_sent(con, cid, d, sent, Fake({"kept": []}))
    assert (s["confirmed"], s["undone"], s["model_calls"]) == (0, 2, 1), s
    rows = db.commitments_as_of(con, cid, "9999-12-31T00:00:00")
    assert [(r["text"], r["status"]) for r in rows] == [("Send Anna the numbers", "open")]

if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
