import db, contacts_in, gmail_sync as g

ME = ["me@gmail.com"]

def msg(i, ms, sender, to, labels=(), cc=(), thread="t1", subject="Hi", body="text"):
    return dict(id=i, threadId=thread, internalDate=str(ms), sender=sender, toRecipients=list(to),
                ccRecipients=list(cc), subject=subject, plaintextBody=body, labelIds=list(labels))

def test_split_and_normalize():
    assert g.split_address('Anna Berg <Anna@Firm.com>') == ("Anna Berg", "anna@firm.com")
    assert g.split_address("anna@firm.com") == (None, "anna@firm.com")
    assert g.real_addresses(["undisclosed-recipients:;", "a@b.com"]) == [(None, "a@b.com")]
    kw = g.normalize(msg("m1", 1792681622000, "Anna <anna@firm.com>", ["me@gmail.com"]))
    assert kw["sent_at"] == "2026-10-22T15:07:02" and kw["thread_id"] == "gmail:t1" and kw["sender"] == "anna@firm.com"
    assert g.normalize(msg("m2", 1, "a@b.com", ["me@gmail.com"], labels=["TRASH"])) is None
    assert g.normalize(msg("m3", 1, "a@b.com", ["me@gmail.com"], labels=["DRAFT"])) is None

def test_ingest_twice_and_sent_finishes_contact():
    con = db.connect()
    cid = contacts_in.start_writing(con, "anna@firm.com", "Anna Berg")
    assert con.execute("SELECT status FROM contacts WHERE id=?", (cid,)).fetchone()["status"] == "provisional"
    ms = [msg("a", 1792681000000, "anna@firm.com", ME),                       # inbound: must not create a contact
          msg("b", 1792681622000, "me@gmail.com", ["anna@firm.com"], ["SENT"]),
          msg("c", 1792681700000, "news@shop.com", ME)]
    s = g.ingest(con, ms, ME, ask=lambda q: "n")
    assert (s["new"], s["already_had"], s["sent_seen"], s["contacts_finished"]) == (3, 0, 1, 1), s
    assert con.execute("SELECT status FROM contacts WHERE id=?", (cid,)).fetchone()["status"] == "active"
    assert db.contact_id_for(con, "news@shop.com") is None                    # inbound-only senders never become contacts
    s2 = g.ingest(con, ms, ME, ask=lambda q: "n")                             # same batch again
    assert (s2["new"], s2["already_had"], s2["contacts_finished"]) == (0, 3, 0), s2
    assert con.execute("SELECT COUNT(*) c FROM emails").fetchone()["c"] == 3
    assert len(db.contact_pool(con, "anna@firm.com")) == 2

def test_query_for_new():
    con = db.connect()
    from datetime import datetime
    assert g.query_for_new(con, 30, now=datetime(2026, 10, 24)) == "after:2026/09/24"
    g.ingest(con, [msg("a", 1792681622000, "x@y.com", ME)], ME)
    assert g.query_for_new(con, 30) == "after:2026/10/21"                      # newest 2026-10-22 minus one day

def test_sent_to_unknown_person_does_nothing():
    con = db.connect()
    s = g.ingest(con, [msg("b", 1792681622000, "me@gmail.com", ["stranger@x.com"], ["SENT"])], ME)
    assert s["sent_seen"] == 1 and s["contacts_finished"] == 0
    assert db.contact_id_for(con, "stranger@x.com") is None


# ---- sync() with a pretend Gmail ----
class Resp:  status = 403
class RateLimit(Exception):
    resp = Resp()
    def __str__(self): return "Quota exceeded ... rateLimitExceeded"

class FakeGmail:
    """threads: list of (thread_id, [(msg_id, ms, sender, to, labels)]) in the order Gmail lists them (newest first)."""
    def __init__(self, threads, fail_on=None):
        self.data, self.fail_on, self.gets, self.failed = threads, fail_on, [], False
        self.queries = []
    def users(self): return self
    def threads(self): return self
    def labels(self):
        used = {l for _, ms_ in self.data for *_x, ls in ms_ for l in ls}
        defs = [{"id": i, "name": i.title(), "type": "system"} for i in ("INBOX", "SENT", "SPAM", "TRASH", "DRAFT", "IMPORTANT", "CATEGORY_UPDATES")]
        defs += [{"id": l, "name": "Personal Admin/" + l, "type": "user"} for l in sorted(used) if l.startswith("Label_")]
        return type("L", (), {"list": lambda s, userId: type("R", (), {"execute": lambda s2: {"labels": defs}})()})()
    def messages(self):
        data = self.data
        def lst(userId, labelIds, pageToken, maxResults):
            ids = [{"id": m} for _, ms_ in data for m, *_x, ls in ms_ if labelIds[0] in ls]
            return type("R", (), {"execute": lambda s: {"messages": ids}})()
        return type("M", (), {"list": staticmethod(lst)})()
    def list(self, userId, q, pageToken, maxResults):
        self.queries.append(q)
        return type("R", (), {"execute": lambda s, ids=[t for t, _ in self.data]: {"threads": [{"id": i} for i in ids]}})()
    def get(self, userId, id, format):
        def run():
            if id == self.fail_on and not self.failed:
                self.failed = True
                raise RateLimit()
            self.gets.append(id)
            msgs = dict(self.data)[id]
            return {"messages": [{"id": m, "threadId": id, "internalDate": str(ms), "labelIds": list(l), "snippet": "x",
                                  "payload": {"headers": [{"name": "From", "value": f}, {"name": "To", "value": ", ".join(t)},
                                                           {"name": "Subject", "value": "S"}], "mimeType": "text/plain", "body": {}}}
                                 for m, ms, f, t, l in msgs]}
        return type("R", (), {"execute": lambda s: run()})()

def test_labels_are_the_folders_and_follow_gmail():
    con = db.connect()
    g_ = FakeGmail([("t2", [("m2", 1792581622000, "x@y.com", ME, ["INBOX", "Label_7"])]),
                    ("t1", [("m1", 1792481622000, "me@gmail.com", ["a@b.com"], ["SENT"])])])
    g.sync(g_, con, ME, sleep=lambda s: None, say=lambda *_: None)
    r = g.sync_labels(g_, con, sleep=lambda s: None)
    names = {x["id"]: x["name"] for x in con.execute("SELECT id, name FROM labels")}
    assert names["INBOX"] == "Inbox" and names["Label_7"] == "Personal Admin/Label_7" and "CATEGORY_UPDATES" not in names      # folders, including nested ones
    mem = lambda lab: {x["message_id"] for x in con.execute("SELECT e.message_id FROM email_labels l JOIN emails e ON e.id=l.email_id WHERE l.label_id=?", (lab,))}
    assert mem("INBOX") == {"m2"} and mem("Label_7") == {"m2"} and mem("SENT") == {"m1"}
    g_.data = [("t2", [("m2", 1792581622000, "x@y.com", ME, ["Label_7"])]), ("t1", g_.data[1][1])]            # you archived it in Gmail
    g.sync_labels(g_, con, sleep=lambda s: None)
    assert mem("INBOX") == set() and mem("Label_7") == {"m2"}                                                  # the database follows

def test_sync_waits_on_limit_and_stores_oldest_first():
    con = db.connect(); sleeps = []
    g_ = FakeGmail([("t3", [("m3", 1792681622000, "x@y.com", ME, [])]),
                    ("t2", [("m2", 1792581622000, "me@gmail.com", ["a@b.com"], ["SENT"])]),
                    ("t1", [("m1", 1792481622000, "x@y.com", ME, [])])], fail_on="t2")
    s = g.sync(g_, con, ME, sleep=sleeps.append, say=lambda *_: None)
    assert s["threads"] == 3 and s["new"] == 3 and sleeps == [30], (s, sleeps)
    assert g_.gets == ["t1", "t2", "t3"]                       # oldest thread first
    assert "-category:promotions" in g_.queries[0]             # automated mail is left out

def test_sync_stops_but_keeps_what_it_stored():
    con = db.connect()
    g_ = FakeGmail([("t2", [("m2", 1792581622000, "x@y.com", ME, [])]), ("t1", [("m1", 1792481622000, "x@y.com", ME, [])])], fail_on="t2")
    class Boom(Exception): pass
    orig = g_.get
    def get(userId, id, format):
        if id == "t2": raise Boom()
        return orig(userId, id, format)
    g_.get = get
    try:
        g.sync(g_, con, ME, sleep=lambda s: None, say=lambda *_: None)
    except Boom:
        pass
    assert con.execute("SELECT COUNT(*) c FROM emails").fetchone()["c"] == 1     # thread t1 was kept
    assert g.query_for_new(con).startswith("after:2026/10/1")                    # next run starts near what is stored



def test_html_is_stored_for_display_and_backfilled():
    import base64
    b64 = lambda s: base64.urlsafe_b64encode(s.encode()).decode()
    payload = {"mimeType": "multipart/alternative", "body": {}, "parts": [
        {"mimeType": "text/plain", "body": {"data": b64("plain hi")}}, {"mimeType": "text/html", "body": {"data": b64("<p><b>html</b> hi</p>")}}]}
    assert g._html(payload) == "<p><b>html</b> hi</p>" and g._body(payload) == "plain hi"
    assert g._html({"mimeType": "text/plain", "body": {"data": b64("x")}}) is None
    con = db.connect()
    m = msg("h1", 1792681000000, "anna@firm.com", ME, thread="th"); m["html_body"] = "<p>one</p>"
    g.ingest(con, [m, msg("h2", 1792681100000, "anna@firm.com", ME, thread="th")], ME, ask=lambda q: "n")
    e1 = con.execute("SELECT id FROM emails WHERE message_id='h1'").fetchone()["id"]
    e2 = con.execute("SELECT id FROM emails WHERE message_id='h2'").fetchone()["id"]
    assert db.email_html(con, e1) == "<p>one</p>" and db.email_html(con, e2) is None
    class Svc:                                                    # backfill asks Gmail again for threads that lack HTML
        asked = []
        def users(s): return s
        def threads(s): return s
        def get(s, userId, id, format):
            Svc.asked.append(id)
            msgs = [{"id": "h2", "payload": {"mimeType": "text/html", "body": {"data": b64("<p>two</p>")}}}]
            return type("R", (), {"execute": lambda s2: {"messages": msgs}})()
    r = g.backfill_html(Svc(), con, say=lambda *_: None)
    assert db.email_html(con, e2) == "<p>two</p>" and r["emails_with_html"] == 1 and Svc.asked == ["th"]
    Svc.asked.clear()
    g.backfill_html(Svc(), con, say=lambda *_: None)
    assert Svc.asked == []                                        # nothing left to fetch: second run does nothing


def test_history_loads_older_mail_newest_first_and_resumes():
    con = db.connect()
    db.add_email(con, "gmail", "have", "2026-10-10T10:00:00", "x@y.com", to=ME, subject="S", body="b", thread_id="gmail:t0")
    assert g.query_for_history(con) == "before:2026/10/11"
    assert g.query_for_history(db.connect()) == ""                         # nothing stored: no date limit
    g_ = FakeGmail([("t3", [("m3", 1790000000000, "x@y.com", ME, [])]), ("t2", [("m2", 1789000000000, "x@y.com", ME, [])]),
                    ("t1", [("m1", 1788000000000, "x@y.com", ME, [])])])
    s = g.sync(g_, con, ME, history=True, max_threads=2, say=lambda *_: None, sleep=lambda s: None)
    assert s["threads"] == 2 and g_.gets == ["t3", "t2"]                    # newest first, stopped after 2
    assert g_.queries[0].startswith("before:2026/10/11") and "-category:promotions" in g_.queries[0]


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
