"""Tests for db.py. Run: python test_db.py   (or: pytest test_db.py)"""
import db


def make():
    con = db.connect()
    db.add_email(con, "enron", "m1", "2001-01-05", "vince@x.com", to=["priya@x.com"], subject="Q3 deck", thread_id="t1")
    db.add_email(con, "enron", "m2", "2001-02-10", "priya@x.com", to=["vince@x.com"], cc=["sam@x.com"], thread_id="t1")
    db.add_email(con, "enron", "m3", "2001-03-01", "vince@x.com", to=["sam@x.com"], cc=["priya@x.com"], thread_id="t2")
    db.add_email(con, "enron", "m4", "2001-03-02", "vince@x.com", to=["sam@x.com"], thread_id="t3")  # priya not on it
    db.add_email(con, "gmail", "g1", "2001-04-01", "Priya@X.com", to=["vince@x.com"], thread_id="t4")  # mixed case
    return con


def test_pool_is_sender_recipient_or_cc():
    con = make()
    ids = [r["message_id"] for r in db.contact_pool(con, "priya@x.com")]
    assert ids == ["m1", "m2", "m3", "g1"]  # m4 excluded, mixed case matched


def test_every_email_has_a_date():
    con = make()
    assert all(r["sent_at"] for r in con.execute("SELECT sent_at FROM emails"))


def test_no_peeking_cutoff():
    con = make()
    ids = [r["message_id"] for r in db.contact_pool(con, "priya@x.com", before="2001-03-01")]
    assert ids == ["m1", "m2"]            # m3 is dated exactly on the cutoff, so excluded
    assert db.contact_pool(con, "priya@x.com", before="2001-01-01") == []


def test_loading_same_email_twice_does_not_duplicate():
    con = make()
    first = db.add_email(con, "enron", "m1", "2001-01-05", "vince@x.com", to=["priya@x.com"], thread_id="t1")
    again = db.add_email(con, "enron", "m1", "2001-01-05", "vince@x.com", to=["priya@x.com"], thread_id="t1")
    assert first == again
    assert con.execute("SELECT COUNT(*) FROM emails WHERE message_id='m1'").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM participants WHERE email_id=?", (first,)).fetchone()[0] == 2


def test_same_message_id_in_two_sources_is_two_emails():
    con = db.connect()
    db.add_email(con, "enron", "x", "2001-01-01", "a@x.com", to=["b@x.com"])
    db.add_email(con, "gmail", "x", "2001-01-01", "a@x.com", to=["b@x.com"])
    assert con.execute("SELECT COUNT(*) FROM emails").fetchone()[0] == 2


def test_thread_grouping_and_cutoff():
    con = make()
    assert [r["message_id"] for r in db.thread(con, "t1")] == ["m1", "m2"]
    assert [r["message_id"] for r in db.thread(con, "t1", before="2001-02-10")] == ["m1"]


def test_contact_has_many_addresses_and_pool_covers_all():
    con = make()
    cid = db.add_contact(con, "Priya@X.com", name="Priya")
    db.add_address(con, cid, "priya.old@y.com", name="P. Rao")
    db.add_email(con, "enron", "m9", "2001-05-01", "priya.old@y.com", to=["vince@x.com"], thread_id="t9")
    assert db.add_contact(con, "priya@x.com") == cid              # same contact, not duplicated
    assert db.addresses(con, cid) == ["priya@x.com", "priya.old@y.com"]
    ids = [r["message_id"] for r in db.contact_pool(con, "priya@x.com")]
    assert "m9" in ids and "m1" in ids


def test_rules_are_kept_by_date():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    db.set_contact_rules(con, cid, "Warm.", effective_from="2001-01-01T00:00:00")
    db.set_contact_rules(con, cid, "Warm, never promise dates.", effective_from="2001-06-01T00:00:00")
    db.set_global_rules(con, "No emojis.", effective_from="2001-01-01T00:00:00")
    assert db.contact_rules(con, cid, "2001-03-01T00:00:00") == "Warm."
    assert db.contact_rules(con, cid).startswith("Warm, never")
    assert db.contact_rules(con, cid, "2000-01-01T00:00:00") == ""
    assert db.global_rules(con) == "No emojis."
    assert db.global_rules(con, "2000-01-01T00:00:00") == ""


def test_uploads_add_remove_and_date_filter():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    u = db.add_upload(con, cid, "brief.txt", "Budget is 40k.", created_at="2001-02-01T00:00:00")
    db.add_upload(con, cid, "b.txt", "later", created_at="2001-05-01T00:00:00")
    assert len(db.uploads(con, cid, before="2001-03-01T00:00:00")) == 1
    db.remove_upload(con, u, removed_at="2001-04-01T00:00:00")
    assert [x["filename"] for x in db.uploads(con, cid)] == ["b.txt"]
    assert len(db.uploads(con, cid, before="2001-03-01T00:00:00")) == 1      # still seen before the removal date
    assert len(db.uploads(con, cid, before="2001-04-15T00:00:00")) == 0      # gone after it
    db.erase_upload(con, u)
    assert con.execute("SELECT COUNT(*) FROM uploads WHERE id=?", (u,)).fetchone()[0] == 0


def test_chat_session_follows_thread_and_can_restart():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    s1 = db.session_for_thread(con, cid, "t1")
    db.add_chat(con, s1, "user", "Reply to her about Q3")
    db.add_chat(con, s1, "assistant", "Draft ready")
    assert db.session_for_thread(con, cid, "t1") == s1            # thread continues, session continues
    s2 = db.start_session(con, cid, "t1")                          # user starts a new one on the same thread
    assert s2 != s1 and db.session_for_thread(con, cid, "t1") == s2
    assert db.session_for_thread(con, cid, "t2") not in (s1, s2)   # another thread, another session
    assert len(db.chat_messages(con, s1)) == 2
    assert len(db.past_chats(con, cid)) == 2


def test_deleting_a_contact_removes_everything_of_theirs():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    db.add_upload(con, cid, "a.txt", "t")
    db.add_chat(con, db.session_for_thread(con, cid, "t1"), "user", "hi")
    db.add_memory_fact(con, cid, "2001-02-01", "Priya owns Q3 deck")
    db.set_contact_rules(con, cid, "x")
    con.execute("DELETE FROM contacts WHERE id=?", (cid,)); con.commit()
    for tbl in ("uploads", "chat_sessions", "chat_messages", "memory_facts", "contact_addresses"):
        assert con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0] == 0, tbl
    assert con.execute("SELECT COUNT(*) FROM rule_versions WHERE contact_id IS NOT NULL").fetchone()[0] == 0


def test_memory_facts_trace_to_email_text_and_respect_cutoff():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    m1 = con.execute("SELECT id FROM emails WHERE message_id='m1'").fetchone()["id"]
    m3 = con.execute("SELECT id FROM emails WHERE message_id='m3'").fetchone()["id"]
    db.add_memory_fact(con, cid, "2001-01-05", "Priya owns the Q3 deck", "I will own the Q3 deck", m1)
    db.add_memory_fact(con, cid, "2001-03-01", "Priya moved to finance", "Starting in finance next week", m3)
    assert [f["fact"] for f in db.memory_facts(con, cid, "2001-02-01")] == ["Priya owns the Q3 deck"]
    assert len(db.memory_facts(con, cid)) == 2
    f = db.memory_facts(con, cid)[1]
    assert (f["source_text"], f["source_email_id"]) == ("Starting in finance next week", m3)
    assert db.memory_facts(con, cid, "2001-01-05") == []          # dated exactly on the cutoff, so excluded
    con.execute("DELETE FROM emails WHERE id=?", (m1,)); con.commit()
    assert db.memory_facts(con, cid)[0]["source_email_id"] is None   # the fact survives, the link clears


def test_removed_facts_vanish_from_their_date_and_can_be_erased():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    f = db.add_memory_fact(con, cid, "2001-01-05", "Priya owns the Q3 deck")
    g = db.add_memory_fact(con, cid, "2001-01-06", "Priya likes calls")
    db.remove_memory_fact(con, f, "2001-04-01T00:00:00")
    assert len(db.memory_facts(con, cid, "2001-03-01")) == 2        # still known before the removal date
    assert [x["id"] for x in db.memory_facts(con, cid, "2001-05-01")] == [g]
    assert [x["id"] for x in db.memory_facts(con, cid)] == [g]
    db.erase_memory_fact(con, g)
    assert db.memory_facts(con, cid) == []


def test_memory_fact_can_point_to_email_chat_or_upload_but_only_one():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    m1 = con.execute("SELECT id FROM emails WHERE message_id='m1'").fetchone()["id"]
    msg = db.add_chat(con, db.session_for_thread(con, cid, "t1"), "user", "Priya prefers calls")
    up = db.add_upload(con, cid, "brief.txt", "Budget is 40k.")
    db.add_memory_fact(con, cid, "2001-01-05", "owns deck", "x", source_email_id=m1)
    db.add_memory_fact(con, cid, "2001-01-06", "prefers calls", "Priya prefers calls", source_chat_message_id=msg)
    db.add_memory_fact(con, cid, "2001-01-07", "budget 40k", "Budget is 40k.", source_upload_id=up)
    assert len(db.memory_facts(con, cid)) == 3
    try:
        db.add_memory_fact(con, cid, "2001-01-08", "two sources", source_email_id=m1, source_upload_id=up)
        assert False
    except Exception as e:
        assert "CHECK" in str(e)
    db.remove_upload(con, up)
    assert [f["source_upload_id"] for f in db.memory_facts(con, cid)][2] == up      # removed upload keeps its link
    db.erase_upload(con, up)
    assert [f["source_upload_id"] for f in db.memory_facts(con, cid)][2] is None    # erased: fact survives, link clears


def test_commitment_lifecycle_and_date_snapshots():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    m1 = con.execute("SELECT id FROM emails WHERE message_id='m1'").fetchone()["id"]   # 2001-01-05
    m3 = con.execute("SELECT id FROM emails WHERE message_id='m3'").fetchone()["id"]   # 2001-03-01
    k = db.add_commitment(con, cid, "Send the Q3 deck by Friday", m1)
    status = lambda d: [c["status"] for c in db.commitments_as_of(con, cid, d)]
    assert status("2001-01-01") == []                  # not made yet
    assert status("2001-02-01") == ["open"]
    db.mark_pending(con, k, "2001-02-20")
    assert status("2001-02-10") == ["open"]            # pending not yet visible on that date
    assert status("2001-02-25") == ["pending"]
    db.resolve_commitment(con, k, m3)
    assert status("2001-02-25") == ["pending"]         # resolved later, so still pending then
    assert status("2001-03-02") == ["resolved"]
    row = con.execute("SELECT opened_email_id, resolved_email_id FROM commitments WHERE id=?", (k,)).fetchone()
    assert (row["opened_email_id"], row["resolved_email_id"]) == (m1, m3)   # linked to both emails


def test_draft_versions_count_up_per_session_and_keep_prompt_copy():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    s1 = db.session_for_thread(con, cid, "t1")
    s2 = db.session_for_thread(con, cid, "t2")
    _, v1 = db.save_draft(con, s1, "model", "Hi Priya", prompt_copy="CONTEXT A")
    _, v2 = db.save_draft(con, s1, "user", "Hi Priya, deck is attached")
    _, other = db.save_draft(con, s2, "model", "Another thread")
    assert (v1, v2, other) == (1, 2, 1)
    assert con.execute("SELECT prompt_copy FROM chat_messages WHERE session_id=? AND is_draft=1 ORDER BY id", (s1,)).fetchone()[0] == "CONTEXT A"
    db.add_chat(con, s1, "user", "make it shorter")                     # ordinary chat is not a draft
    assert db.save_draft(con, s1, "model", "Hi P")[1] == 3
    assert len(db.past_chats(con, cid)) == 5                           # drafts show up in past chats too


def test_approving_marks_only_that_draft():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    s = db.session_for_thread(con, cid, "t1")
    a, _ = db.save_draft(con, s, "model", "v1")
    b, _ = db.save_draft(con, s, "model", "v2")
    db.approve_draft(con, b)
    assert [r["approved"] for r in db.chat_messages(con, s)] == [0, 1]


def test_list_drafts_in_order_skips_chat():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    s = db.session_for_thread(con, cid, "t1")
    db.save_draft(con, s, "model", "first")
    db.add_chat(con, s, "user", "shorter please")
    db.save_draft(con, s, "model", "second")
    assert [(d["version"], d["content"]) for d in db.list_drafts(con, s)] == [(1, "first"), (2, "second")]


def test_deleting_a_contact_deletes_its_drafts():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    db.save_draft(con, db.session_for_thread(con, cid, "t1"), "model", "Hi")
    con.execute("DELETE FROM contacts WHERE id=?", (cid,)); con.commit()
    assert con.execute("SELECT COUNT(*) FROM chat_messages WHERE is_draft=1").fetchone()[0] == 0


def test_request_log_records_cost_and_delay():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    did, _ = db.save_draft(con, db.session_for_thread(con, cid, "t1"), "model", "Hi")
    db.log_request(con, "draft", model="m", input_tokens=1000, output_tokens=200, latency_ms=1700, cost_usd=0.0042, message_id=did)
    db.log_request(con, "critic", model="m", cost_usd=0.003, message_id=did)
    total = con.execute("SELECT SUM(cost_usd) FROM request_log WHERE message_id=?", (did,)).fetchone()[0]
    assert abs(total - 0.0072) < 1e-9


def test_commitment_can_come_from_chat_or_upload_or_no_source():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    msg = db.add_chat(con, db.session_for_thread(con, cid, "t1"), "user", "I promised Priya the numbers", created_at="2001-02-01T00:00:00")
    up = db.add_upload(con, cid, "brief.txt", "Priya sends the budget by May.", created_at="2001-03-01T00:00:00")
    k1 = db.add_commitment(con, cid, "Send Priya the numbers", opened_chat_message_id=msg)
    k2 = db.add_commitment(con, cid, "Priya sends budget", direction="owed_to_me", opened_upload_id=up)
    k3 = db.add_commitment(con, cid, "Imported from M2", opened_at="2001-01-01T00:00:00")
    db.resolve_commitment(con, k1, resolved_at="2001-04-01T00:00:00")
    st = {c["text"]: c["status"] for c in db.commitments_as_of(con, cid, "2001-05-01")}
    assert st == {"Imported from M2": "open", "Send Priya the numbers": "resolved", "Priya sends budget": "open"}
    assert [c["text"] for c in db.commitments_as_of(con, cid, "2001-02-15")] == ["Imported from M2", "Send Priya the numbers"]
    try:
        db.add_commitment(con, cid, "x")
        assert False
    except ValueError:
        pass
    try:
        con.execute("UPDATE commitments SET opened_email_id=1 WHERE id=?", (k1,))
        assert False
    except Exception as e:
        assert "CHECK" in str(e)


def test_commitment_marker_limits_what_is_read():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    assert db.commitments_marker(con, cid) is None
    assert len(db.emails_to_check(con, "priya@x.com", db.commitments_marker(con, cid))) == 4     # first time: everything
    db.set_commitments_marker(con, cid, "2001-02-10")
    new = db.emails_to_check(con, "priya@x.com", db.commitments_marker(con, cid))
    assert [r["message_id"] for r in new] == ["m3", "g1"]                                          # only newer, any thread
    db.set_commitments_marker(con, cid, "2001-05-01")
    assert db.emails_to_check(con, "priya@x.com", db.commitments_marker(con, cid)) == []           # nothing new: no model call
    db.reset_commitments_marker(con, cid)
    assert len(db.emails_to_check(con, "priya@x.com", db.commitments_marker(con, cid))) == 4     # full reread on demand


def test_commitment_direction():
    con = make()
    cid = db.add_contact(con, "priya@x.com")
    m1 = con.execute("SELECT id FROM emails WHERE message_id='m1'").fetchone()["id"]
    db.add_commitment(con, cid, "I send the deck", m1)
    db.add_commitment(con, cid, "Priya sends the numbers", m1, direction="owed_to_me")
    d = [c["direction"] for c in db.commitments_as_of(con, cid, "2001-02-01")]
    assert d == ["owed_by_me", "owed_to_me"]
    try:
        db.add_commitment(con, cid, "x", m1, direction="other")
        assert False
    except Exception as e:
        assert "CHECK" in str(e)


def test_email_keeps_date_thread_and_names():
    con = db.connect()
    db.add_email(con, "enron", "n1", "2001-01-05T09:00:00", "v@x.com", to=["p@x.com"], subject="Deck",
                 thread_id="t1", sender_name="Vince K", names={"p@x.com": "Priya R"})
    e = con.execute("SELECT * FROM emails").fetchone()
    assert (e["sent_at"], e["thread_id"]) == ("2001-01-05T09:00:00", "t1")
    names = {r["address"]: r["name"] for r in con.execute("SELECT address, name FROM participants")}
    assert names == {"v@x.com": "Vince K", "p@x.com": "Priya R"}


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print("ok  ", t.__name__)
    print(f"{len(tests)} passed")
