import io, os, tempfile, contextlib
import db, assistant as A
from test_drafting import Script, make, DRAFT

ME = "me@x.com"


def fresh_db():
    path = os.path.join(tempfile.mkdtemp(), "t.db")
    os.environ["ASSISTANT_DB"] = path
    con = db.connect(path)
    db.add_email(con, "gmail", "1", "2026-10-20T10:00:00", "anna@firm.com", to=[ME], subject="Budget", body="Can you send the deck by Friday?", thread_id="gmail:T1", names={"anna@firm.com": "Anna"})
    con.close()
    return path


def run(*argv):
    out = io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out):
        try:
            A.main(["--me", ME, *argv])
        except SystemExit as ex:
            code = ex.code
    return out.getvalue(), code


def test_whole_flow_on_the_command_line():
    fresh_db()
    drafter = Script(DRAFT, "Hi Anna, deck coming. Thomas")
    critic = Script({"edits": []}, {"edits": [{"find": "deck coming", "replace": "the deck is attached", "reason": "exact"}]})
    A.make_ctx = lambda con, a: make(con, drafter, critic)
    out, _ = run("inbox", "--days", "9999")
    assert "Anna <anna@firm.com>" in out and "no draft yet" in out and "gmail:T1" in out
    out, _ = run("draft", "gmail:T1")
    assert "DRAFT 1 (version 1)" in out and DRAFT in out and "cost about $" in out
    out, _ = run("revise", "1", "shorter please")
    assert "version 2" in out and "[-deck coming-]{+the deck is attached+}" in out and "accept 3" in out
    out, _ = run("accept", "3")
    assert "Applied 1 edit(s)" in out and "Hi Anna, the deck is attached. Thomas" in out
    out, _ = run("audit", "4")
    assert "Context audit" in out and "THE EMAIL YOU ARE REPLYING TO" in out
    out, _ = run("show", "gmail:T1")
    assert "Draft 1 v1 by model" in out and "Draft 4 v3 by you" in out
    out, code = run("edit", "4")                                                    # missing text: a clear message, not a crash
    assert code != 0 or "Give the new text" in out
    out, code = run("accept", "4")
    assert code == 1 and "no proposed edits" in out
    out, _ = run("reject", "4")
    assert "Not saved to Gmail." in out


def test_missing_my_address_is_explained():
    fresh_db()
    os.environ.pop("ASSISTANT_ME", None)
    out = io.StringIO()
    try:
        A.main(["inbox"])
    except SystemExit as ex:
        assert "--me" in str(ex)


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
