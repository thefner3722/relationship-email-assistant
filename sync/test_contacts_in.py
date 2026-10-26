import json, os, tempfile
import db, contacts_in as c


def test_add_and_second_address_and_list():
    con = db.connect()
    cid = c.add(con, "Priya@X.com", "Priya Rao")
    assert c.add(con, "priya@x.com") == cid                     # adding again returns the same contact
    c.add_address(con, "priya@x.com", "priya.old@y.com", "P. Rao")
    assert c.listing(con) == [(cid, "Priya Rao", ["priya@x.com", "priya.old@y.com"])]


def test_clear_errors():
    con = db.connect()
    c.add(con, "a@x.com"); c.add(con, "b@x.com")
    for fn, words in [(lambda: c.add(con, "nope"), "not an email"),
                      (lambda: c.add_address(con, "zzz@x.com", "q@x.com"), "No contact"),
                      (lambda: c.add_address(con, "a@x.com", "b@x.com"), "belongs to another"),
                      (lambda: c.delete(con, "a@x.com"), "--confirm"),
                      (lambda: c.delete(con, "zzz@x.com", True), "No contact")]:
        try:
            fn(); assert False
        except c.ContactError as e:
            assert words in str(e)
    assert len(c.listing(con)) == 2


def test_delete_removes_theirs_but_keeps_emails():
    con = db.connect()
    cid = c.add(con, "a@x.com")
    db.add_email(con, "enron", "m1", "2001-01-01T00:00:00", "a@x.com", to=["me@x.com"])
    db.add_upload(con, cid, "f.txt", "t")
    c.delete(con, "a@x.com", confirm=True)
    assert con.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM emails").fetchone()[0] == 1


def test_load_enron_contacts_file():
    p = os.path.join(tempfile.mkdtemp(), "contacts.jsonl")
    rows = [{"address": "a@x.com", "name": "A"}, {"address": "b@x.com", "name": ""}]
    open(p, "w").write("\n".join(json.dumps(r) for r in rows))
    con = db.connect()
    assert c.load_enron_contacts(con, p) == 2
    assert c.load_enron_contacts(con, p) == 2                   # loading twice does not duplicate
    assert len(c.listing(con)) == 2


def answers(*a):
    it = iter(a)
    return lambda prompt: next(it)


def base():
    con = db.connect()
    cid = c.add(con, "priya@x.com", "Priya Rao")
    return con, cid


def status(con, cid):
    return con.execute("SELECT status FROM contacts WHERE id=?", (cid,)).fetchone()["status"]


def test_start_writing_known_address_is_that_contact():
    con, cid = base()
    assert c.start_writing(con, "Priya@X.com") == cid


def test_new_address_is_provisional_and_hidden_from_the_list():
    con, cid = base()
    p = c.start_writing(con, "bob@other.com", "Bob Lee")
    assert status(con, p) == "provisional"
    assert c.start_writing(con, "bob@other.com") == p                     # writing again reuses it
    assert [x[0] for x in c.listing(con)] == [cid]


def test_assigning_by_hand_joins_an_existing_contact():
    con, cid = base()
    assert c.start_writing(con, "priya.r@gmail.com", same_as="priya@x.com") == cid
    assert db.addresses(con, cid) == ["priya@x.com", "priya.r@gmail.com"]
    assert len(c.listing(con)) == 1


def test_retyping_a_typo_does_not_make_a_second_contact():
    con, cid = base()
    p = c.start_writing(con, "bob@othr.com")
    c.fix_address(con, p, "bob@othr.com", "bob@other.com")
    assert db.addresses(con, p) == ["bob@other.com"]
    assert con.execute("SELECT COUNT(*) FROM contacts WHERE status='provisional'").fetchone()[0] == 1


def test_sent_makes_it_permanent_when_nobody_is_similar():
    con, cid = base()
    p = c.start_writing(con, "bob@other.com", "Bob Lee")
    assert c.on_sent(con, p, ask=answers()) == p and status(con, p) == "active"      # no question asked


def test_sent_asks_when_someone_is_similar_and_merges_on_yes():
    con, cid = base()
    p = c.start_writing(con, "priya.r@gmail.com", "Priya Rao")
    s = db.session_for_thread(con, p, "t1")
    db.add_chat(con, s, "user", "hello")
    db.set_contact_rules(con, p, "Warm.")
    assert c.on_sent(con, p, ask=answers("y")) == cid
    assert db.addresses(con, cid) == ["priya@x.com", "priya.r@gmail.com"]
    assert con.execute("SELECT COUNT(*) FROM contacts").fetchone()[0] == 1
    assert db.contact_rules(con, cid) == "Warm." and len(db.past_chats(con, cid)) == 1     # everything moved over


def test_merge_keeps_the_known_contacts_rules():
    con, cid = base()
    db.set_contact_rules(con, cid, "Formal, no dates.")
    p = c.start_writing(con, "priya.r@gmail.com", "Priya Rao")
    db.set_contact_rules(con, p, "Casual.")
    c.on_sent(con, p, ask=answers("y"))
    assert db.contact_rules(con, cid) == "Formal, no dates."


def test_assign_before_sending_gives_the_draft_the_known_persons_context():
    con, cid = base()
    db.set_contact_rules(con, cid, "Formal.")
    db.add_email(con, "enron", "m1", "2001-01-01T00:00:00", "priya@x.com", to=["me@x.com"])
    p = c.start_writing(con, "priya.r@gmail.com", "Priya Rao")
    s = db.session_for_thread(con, p, "t9")
    db.add_chat(con, s, "user", "draft to Priya")
    assert c.assign_now(con, p, "priya@x.com") == cid
    assert db.contact_rules(con, cid) == "Formal."
    assert len(db.past_chats(con, cid)) == 1 and db.contact_id_for(con, "priya.r@gmail.com") == cid
    assert len(db.contact_pool(con, "priya.r@gmail.com")) == 1 and len(db.contact_pool(con, "priya@x.com")) == 1     # same person now: same pool
    for bad in (lambda: c.assign_now(con, cid, "priya@x.com"), lambda: c.assign_now(con, 999, "priya@x.com")):
        try:
            bad(); assert False
        except c.ContactError:
            pass


def test_name_matching_handles_last_first_and_middle_initials():
    con = db.connect()
    c.add(con, "kevin.moore@enron.com", "Kevin G Moore")
    c.add(con, "mike.roberts@enron.com", "Mike A Roberts")
    assert [m[1] for m in c.find_matches(con, "g..moore@enron.com", "Moore, Kevin G.")] == ["same name"]
    assert [m[1] for m in c.find_matches(con, "a..roberts@enron.com", "Roberts, Mike A.")] == ["same name"]
    assert c.find_matches(con, "bob@z.com", "Bob") == []              # one word is not enough to match on


def test_merge_command_joins_two_contacts_and_their_emails():
    con = db.connect()
    a = c.add(con, "kevin.moore@enron.com", "Kevin G Moore"); b = c.add(con, "g..moore@enron.com", "Moore, Kevin G.")
    db.add_email(con, "enron", "m1", "2000-01-01T00:00:00", "kevin.moore@enron.com", to=["v@x.com"])
    db.add_email(con, "enron", "m2", "2001-06-01T00:00:00", "g..moore@enron.com", to=["v@x.com"])
    c.merge(con, b, a)
    assert [x[0] for x in c.listing(con)] == [a]
    assert db.addresses(con, a) == ["kevin.moore@enron.com", "g..moore@enron.com"]
    assert len(db.contact_pool(con, "kevin.moore@enron.com")) == 2           # one pool across both addresses


def test_sent_with_no_to_a_lookalike_makes_a_new_contact():
    con, cid = base()
    p = c.start_writing(con, "priya.r@gmail.com", "Priya Rao")
    assert c.on_sent(con, p, ask=answers("n")) == p and status(con, p) == "active"
    assert len(c.listing(con)) == 2


def test_discard_and_expiry_remove_only_provisional_contacts():
    con, cid = base()
    p1 = c.start_writing(con, "a@z.com"); p2 = c.start_writing(con, "b@z.com")
    c.discard(con, p1); c.discard(con, cid)                                # an active contact is never discarded
    assert con.execute("SELECT COUNT(*) FROM contacts").fetchone()[0] == 2
    assert c.expire_provisional(con, days=7, now="2099-01-01T00:00:00") == 1
    assert [x[0] for x in c.listing(con)] == [cid]


if __name__ == "__main__":
    for k, v in sorted(globals().items()):
        if k.startswith("test_"):
            v(); print("ok  ", k)
