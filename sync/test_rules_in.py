import os, tempfile
import db, rules_in as r


def setup():
    con = db.connect(); db.add_contact(con, "priya@x.com"); return con


def test_set_contact_rules_keeps_versions():
    con = setup()
    r.set_contact(con, "Priya@X.com", "Warm.", "2001-01-01T00:00:00")
    r.set_contact(con, "priya@x.com", "Warm, no dates.", "2001-06-01T00:00:00")
    cid = db.contact_id_for(con, "priya@x.com")
    assert db.contact_rules(con, cid, "2001-03-01T00:00:00") == "Warm."
    assert r.show_contact(con, "priya@x.com") == "Warm, no dates."
    assert con.execute("SELECT COUNT(*) FROM rule_versions").fetchone()[0] == 2


def test_global_rules_and_text_from_file():
    con = setup()
    p = os.path.join(tempfile.mkdtemp(), "g.txt"); open(p, "w").write("No emojis.\n")
    r.set_global(con, "@" + p)
    assert db.global_rules(con) == "No emojis."
    r.set_global(con, "-")
    assert db.global_rules(con) == ""                       # cleared, history kept
    assert con.execute("SELECT COUNT(*) FROM rule_versions WHERE contact_id IS NULL").fetchone()[0] == 2


def test_clear_errors():
    con = setup()
    for fn, words in [(lambda: r.set_contact(con, "nobody@x.com", "x"), "No contact"),
                      (lambda: r.set_contact(con, "priya@x.com", "  "), "empty"),
                      (lambda: r.set_global(con, "@/no/such.txt"), "not found")]:
        try:
            fn(); assert False
        except r.RulesError as e:
            assert words in str(e)
    assert con.execute("SELECT COUNT(*) FROM rule_versions").fetchone()[0] == 0


if __name__ == "__main__":
    for k, v in sorted(globals().items()):
        if k.startswith("test_"):
            v(); print("ok  ", k)
