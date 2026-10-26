import base64, email, json, re, os
import db, drafting as d, review as rv, gmail_draft as g
from test_drafting import Script, make, setup, DRAFT


class FakeGmail:
    def __init__(self, fail=False): self.created, self.fail, self.calls = [], fail, []
    def users(self): return self
    def drafts(self): return self
    def create(self, userId, body):
        self.calls.append(("create", body)); self.body = body; return self
    def execute(self):
        if self.fail: raise RuntimeError("quota")
        self.created.append(self.body); return {"id": "r%d" % len(self.created)}
    def __getattr__(self, name): raise AssertionError("the app used Gmail method " + name)


def drafted():
    con = setup()
    commit = Script({"new": ["I will send the deck today"], "fulfilled": []})
    ctx = make(con, Script(DRAFT), Script({"edits": []}))
    ctx.models.roles["commitments"]["call"] = commit
    r = d.write_reply(con, ctx, "gmail:T1")
    return con, ctx, r["draft_id"]


def test_nothing_reaches_gmail_until_approved_and_reject_saves_nothing():
    con, ctx, did = drafted()
    gm = FakeGmail()
    assert gm.created == [] and db.gmail_draft_for(con, did) is None            # drafting alone never touches Gmail
    assert rv.reject(con, did)["message"] == "Not saved to Gmail." and gm.calls == []
    assert con.execute("SELECT approved FROM chat_messages WHERE id=?", (did,)).fetchone()[0] == 0


def test_approve_creates_a_gmail_draft_in_the_thread_and_records_promises():
    con, ctx, did = drafted()
    gm = FakeGmail()
    r = rv.approve(con, ctx, did, gm)
    assert len(gm.created) == 1 and r["gmail_draft_id"] == "r1" and "press Send yourself" in r["message"]
    body = gm.created[0]["message"]
    assert body["threadId"] == "T1"
    m = email.message_from_bytes(base64.urlsafe_b64decode(body["raw"]))
    assert m["To"] == "anna@firm.com" and m["Subject"] == "Re: Budget" and DRAFT in m.get_payload(decode=True).decode()
    assert db.gmail_draft_for(con, did) == "r1"
    assert con.execute("SELECT approved FROM chat_messages WHERE id=?", (did,)).fetchone()[0] == 1
    cid = db.contact_id_for(con, "anna@firm.com")
    rows = db.commitments_as_of(con, cid, "9999-12-31T00:00:00")
    assert [(x["text"], x["opened_chat_message_id"]) for x in rows] == [("I will send the deck today", did)]       # sourced to the draft
    try:
        rv.approve(con, ctx, did, gm); assert False
    except d.DraftError as ex:
        assert "already saved" in str(ex)


def test_gmail_failure_or_missing_access_is_shown_and_nothing_is_marked():
    con, ctx, did = drafted()
    for service, word in ((FakeGmail(fail=True), "did not save"), (None, "not set up")):
        try:
            rv.approve(con, ctx, did, service); assert False
        except d.DraftError as ex:
            assert word in str(ex)
    assert con.execute("SELECT approved FROM chat_messages WHERE id=?", (did,)).fetchone()[0] == 0
    assert db.gmail_draft_for(con, did) is None
    assert db.commitments_as_of(con, db.contact_id_for(con, "anna@firm.com"), "9999-12-31T00:00:00") == []


def test_audit_totals_match_the_request_log():
    con, ctx, did = drafted()
    a = rv.audit_data(con, did)
    log = con.execute("SELECT COUNT(*), SUM(cost_usd), SUM(input_tokens) FROM request_log WHERE message_id=?", (did,)).fetchone()
    assert a["totals"]["calls"] == log[0] == 2 and abs(a["totals"]["usd"] - log[1]) < 1e-12 and a["totals"]["tokens_in"] == log[2]
    t = rv.audit_text(con, did)
    assert "2 calls" in t and "Saved to Gmail: no" in t and "drafter=d-model" in t and "THE EMAIL YOU ARE REPLYING TO" in t
    assert "----- USER -----" in rv.audit_text(con, did, full=True)
    rv.approve(con, ctx, did, FakeGmail())
    assert "Saved to Gmail: yes" in rv.audit_text(con, did)
    assert "3 calls" in rv.audit_text(con, did)                                   # the promise check is counted too


def test_audit_of_an_edited_version_counts_the_calls_that_made_its_context():
    con, ctx, did = drafted()
    base = rv.audit_data(con, did)["totals"]
    mine = d.save_user_edit(con, ctx, did, DRAFT + " Cheers")
    a = rv.audit_data(con, mine["draft_id"])
    assert a["version"] == 2 and a["totals"]["calls"] >= base["calls"] and a["totals"]["usd"] >= base["usd"] > 0
    assert "made by you" in rv.audit_text(con, mine["draft_id"]) and "version 2" in rv.audit_text(con, mine["draft_id"])


def test_there_is_no_send_anywhere_in_the_code():
    here = os.path.dirname(os.path.abspath(__file__))
    bad = re.compile(r"\.send\(|messages\(\)\.send|drafts\(\)\.send|\bsendmail\b|\.sendmail\(|smtplib")
    for f in ("gmail_draft.py", "review.py", "drafting.py", "assemble.py", "search.py", "models.py", "assistant.py", "webapp.py"):
        p = os.path.join(here, f)
        if os.path.exists(p):
            assert not bad.search(open(p).read()), f


def test_gmail_helpers():
    assert g.reply_subject("Budget") == "Re: Budget" and g.reply_subject("Re: Budget") == "Re: Budget" and g.reply_subject("Sv: Hej") == "Sv: Hej"
    assert g.address_of("Anna Berg <anna@firm.com>") == "anna@firm.com" and g.address_of("a@b.c") == "a@b.c"


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
