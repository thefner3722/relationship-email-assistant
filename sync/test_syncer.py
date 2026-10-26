import os, json, tempfile
from datetime import datetime, timezone
import db, syncer as S, launcher
from test_gmail_sync import FakeGmail, ME


def ms(day):                                    # "2026-10-20" -> milliseconds
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)


class DatedGmail(FakeGmail):
    """Like FakeGmail but honours after:/before: in the search, as Gmail does."""
    def list(self, userId, q, pageToken, maxResults):
        self.queries.append(q)
        out = []
        for tid, msgs in self.data:
            newest = max(m[1] for m in msgs)
            for tok in q.split():
                if tok.startswith("before:") and not newest < ms(tok[7:].replace("/", "-")):
                    break
                if tok.startswith("after:") and not newest >= ms(tok[6:].replace("/", "-")):
                    break
            else:
                out.append({"id": tid})
        return type("R", (), {"execute": lambda s: {"threads": out}})()


THREADS = [("t4", [("m4", ms("2026-10-20"), "x@y.com", ME, [])]), ("t3", [("m3", ms("2026-10-10"), "x@y.com", ME, [])]),
           ("t2", [("m2", ms("2026-10-05"), "x@y.com", ME, [])]), ("t1", [("m1", ms("2026-10-01"), "x@y.com", ME, [])]),
           ("t0", [("m0", ms("2026-09-20"), "x@y.com", ME, [])])]


def make(history=True, service=None, chunk=2):
    path = os.path.join(tempfile.mkdtemp(), "s.db")
    con = db.connect(path)
    db.add_email(con, "gmail", "m4", "2026-10-20T00:00:00", "x@y.com", to=ME, subject="S", body="b", thread_id="gmail:t4")
    con.execute("CREATE TABLE IF NOT EXISTS sync_state (key TEXT PRIMARY KEY, value TEXT)")
    con.execute("INSERT INTO sync_state VALUES('history_before','2026-10-20')"); con.execute("INSERT INTO sync_state VALUES('walk_v2','1')"); con.commit()      # the new-mail check starts here, history goes backwards
    con.close()
    return S.Syncer(path, ME, service or DatedGmail(THREADS), chunk=chunk, history=history, sleep=lambda s: None, now=lambda: 1.0), path


def test_rounds_load_the_whole_mailbox_in_steps_then_stop_loading_history():
    s, path = make()
    assert s.status()["emails"] == 1 and not s.status()["history_done"]
    rounds = 0
    while not s.status()["history_done"] and rounds < 10:
        s.run_once(); rounds += 1
    st = s.status()
    assert st["history_done"] and st["emails"] == 5 and st["phase"] == "done" and st["message"] == "Gmail is up to date", st
    assert 2 <= rounds <= 6                                            # took several chunks, not one giant call
    con = db.connect(path)
    assert con.execute("SELECT COUNT(*) c FROM emails").fetchone()["c"] == 5       # nothing twice
    assert con.execute("SELECT COUNT(*) c FROM email_html").fetchone()["c"] == 5   # every email checked for HTML (none had any: marked, not refetched)
    gets, nq = len(s.service.gets), len(s.service.queries)
    s.run_once()                                                       # a later round: only the new-mail check, no history, no HTML refetch
    assert len(s.service.queries) == nq + 1 and not s.service.queries[-1].startswith("before:")
    assert len(s.service.gets) - gets <= 1                             # at most the newest thread again


def test_no_history_mode_only_takes_new_mail():
    s, path = make(history=False)
    s.run_once()
    assert s.status()["emails"] == 1 and s.status()["history_done"] and s.status()["phase"] == "done"


def test_a_failure_is_shown_and_does_not_crash_the_loop():
    class Down:
        def users(self): raise ConnectionError("no network")
    s, _ = make(service=Down())
    waits = []
    s.stop.wait = lambda t: (waits.append(t), s.stop.set())[0]         # one pass of the loop, then stop
    s.loop()
    st = s.status()
    assert st["phase"] == "error" and "no network" in st["error"] and waits == [60]


def test_status_endpoint_and_config():
    import webapp, test_webapp as T
    s, path = make()
    client = webapp.create_app(path, None, lambda: None, ME, status_fn=s.status).test_client()
    j = client.get("/api/status").get_json()
    assert j["emails"] == 1 and j["phase"] == "starting"
    off = T.make_app()[0].get("/api/status").get_json()
    assert off["phase"] == "off"
    cwd = os.getcwd(); os.chdir(tempfile.mkdtemp())
    try:
        assert launcher.load_me("A@x.com, b@y.com") == ["a@x.com", "b@y.com"]
        assert json.load(open("assistant_config.json")) == {"me": ["a@x.com", "b@y.com"]}
        assert launcher.load_me() == ["a@x.com", "b@y.com"]            # remembered: no question the second time
    finally:
        os.chdir(cwd)


def test_old_mail_from_folders_does_not_hide_a_hole_in_the_recent_history():
    """The bug: a 2005 email stored from a folder made 'older than the oldest stored' mean nothing, so a hole was never filled."""
    s, path = make()
    con = db.connect(path)
    db.add_email(con, "gmail", "old", "2005-04-26T00:00:00", "x@y.com", to=ME, subject="S", body="b", thread_id="gmail:old")
    con.commit(); con.close()
    for _ in range(8):
        s.run_once()
        if s.status()["history_done"]:
            break
    st = s.status()
    assert st["history_done"] and st["emails"] >= 5, st                 # t3, t2, t1, t0 were all fetched although a 2005 email exists


def test_mail_older_than_the_limit_is_not_loaded():
    s, path = make()
    s.max_years = 1
    s.now = lambda: __import__("datetime").datetime(2026, 10, 24).timestamp()
    rounds = 0
    while not s.status()["history_done"] and rounds < 10:
        s.run_once(); rounds += 1
    con = db.connect(path)
    oldest = con.execute("SELECT MIN(sent_at) FROM emails").fetchone()[0]
    con.close()
    assert s.status()["history_done"] and oldest >= "2025-10-24", oldest


def test_a_long_old_thread_does_not_make_the_loader_skip_the_months_in_between():
    threads = [("t4", [("m4", ms("2026-10-20"), "x@y.com", ME, [])]),
               ("tl", [("l1", ms("2021-01-05"), "x@y.com", ME, []), ("l2", ms("2026-10-15"), "x@y.com", ME, [])]),   # started years ago, still active
               ("t2", [("m2", ms("2026-02-01"), "x@y.com", ME, [])]),                                                # the months in between
               ("t1", [("m1", ms("2025-12-10"), "x@y.com", ME, [])]),
               ("t0", [("m0", ms("2025-11-20"), "x@y.com", ME, [])])]
    s, path = make(service=DatedGmail(threads), chunk=2)
    con = db.connect(path)
    db.add_email(con, "gmail", "l1", "2021-01-05T00:00:00", "x@y.com", to=ME, subject="old", body="b", thread_id="gmail:tl")
    db.add_email(con, "gmail", "l2", "2026-10-15T00:00:00", "x@y.com", to=ME, subject="new", body="b", thread_id="gmail:tl")
    con.close()
    rounds = 0
    while not s.status()["history_done"] and rounds < 10:
        s.run_once(); rounds += 1
    con = db.connect(path)
    got = {r["message_id"] for r in con.execute("SELECT message_id FROM emails")}
    assert {"m2", "m1", "m0"} <= got, got


def test_the_one_time_reset_walks_back_from_today_again():
    s, path = make()
    con = db.connect(path)
    con.execute("DELETE FROM sync_state WHERE key='walk_v2'"); con.execute("UPDATE sync_state SET value='2020-01-01' WHERE key='history_before'"); con.commit()
    assert s._cursor(con) == datetime.fromtimestamp(s.now()).strftime("%Y-%m-%d")
    con.close()


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
