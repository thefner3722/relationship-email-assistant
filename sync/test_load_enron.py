import json, tempfile, os
import db, load_enron as le


def run(rows):
    p = tempfile.mktemp(suffix=".jsonl")
    open(p, "w").write("\n".join(json.dumps(r) for r in rows))
    con = db.connect()
    out = le.load(con, p)
    os.remove(p)
    return con, out


def row(mid, date, sub, frm="vince@enron.com", to=("priya@x.com",), cc=()):
    return dict(message_id=mid, date=date, subject=sub, body="b", **{"from": frm}, to=list(to), cc=list(cc))


def test_thread_from_subject_and_duplicates():
    con, (n, bad) = run([row("1", "2001-01-05T10:00:00", "Deck"),
                         row("2", "2001-01-06T10:00:00", "RE: Re: deck"),
                         row("2", "2001-01-06T10:00:00", "RE: Re: deck", to=("other@x.com",))])
    assert con.execute("SELECT COUNT(*) FROM emails").fetchone()[0] == 2
    assert len({e["thread_id"] for e in db.contact_pool(con, "priya@x.com")}) == 1


def tids(con):
    return {r["message_id"]: r["thread_id"] for r in con.execute("SELECT message_id, thread_id FROM emails")}


def test_same_subject_but_different_people_are_different_threads():
    con, _ = run([row("1", "2001-01-05T10:00:00", "Update", frm="a@x.com", to=("b@x.com",)),
                  row("2", "2001-01-06T10:00:00", "Update", frm="c@x.com", to=("d@x.com",))])
    t = tids(con)
    assert t["1"] != t["2"]


def test_same_subject_and_people_but_more_than_30_days_apart_are_different_threads():
    con, _ = run([row("1", "2001-01-05T10:00:00", "Update"),
                  row("2", "2001-01-20T10:00:00", "Re: Update", frm="priya@x.com", to=("vince@enron.com",)),
                  row("3", "2001-03-20T10:00:00", "Re: Update")])
    t = tids(con)
    assert t["1"] == t["2"] and t["3"] != t["2"]      # the window moves with each reply, but 59 days of silence breaks it


def test_timezones_are_normalised_and_missing_dates_skipped():
    con, (n, bad) = run([row("1", "2001-01-05T10:00:00+02:00", "a"), row("2", "garbage", "b")])
    assert bad == 1
    assert db.contact_pool(con, "priya@x.com")[0]["sent_at"] == "2001-01-05T08:00:00"
