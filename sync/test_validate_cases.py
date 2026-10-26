import json, db, validate_cases as V


def make():
    con = db.connect()
    db.add_email(con, "gmail", "1", "2026-01-01T10:00:00", "a@b.com", to=["me@x.com"], subject="Plan", body="We agreed the deadline is 14 March.", thread_id="gmail:T")
    return con


def case():
    return {"case": "t1", "need": 1, "incoming": {"subject": "When?", "body": "What date did we pick?"}, "needed": [[{"id": 1}]], "facts": ["14 March"]}


def test_a_good_case_passes_and_a_leaky_one_is_caught():
    con = make()
    good = lambda s, u: json.dumps({"answerable": True, "uses_every_email": True, "answer": "14 March"}) if "OLD EMAILS" in u else json.dumps({"answerable": False})
    assert V.validate(con, [case()], good)[0]["problems"] == []
    leaky = lambda s, u: json.dumps({"answerable": True, "uses_every_email": True, "answer": "x"})
    assert "answerable without any old email" in V.validate(con, [case()], leaky)[0]["problems"]


def test_a_missing_fact_is_caught():
    con = make()
    c = case(); c["facts"] = ["31 April"]
    ok = lambda s, u: json.dumps({"answerable": "OLD EMAILS" in u, "uses_every_email": True})
    assert any("31 April" in p for p in V.validate(con, [c], ok)[0]["problems"])
