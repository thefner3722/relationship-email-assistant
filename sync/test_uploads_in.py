import os, tempfile
import db, uploads_in as u


def tmp(name, data, mode="w"):
    p = os.path.join(tempfile.mkdtemp(), name)
    with open(p, mode) as f:
        f.write(data)
    return p


def setup():
    con = db.connect()
    db.add_contact(con, "priya@x.com", name="Priya")
    return con


def test_text_file_is_added_to_the_right_contact():
    con = setup()
    uid = u.upload_file(con, "Priya@X.com", tmp("brief.txt", "Budget is 40k."))
    row = con.execute("SELECT * FROM uploads WHERE id=?", (uid,)).fetchone()
    assert (row["filename"], row["text"]) == ("brief.txt", "Budget is 40k.")


def test_pdf_text_is_read():
    from reportlab.pdfgen import canvas
    p = os.path.join(tempfile.mkdtemp(), "plan.pdf")
    c = canvas.Canvas(p); c.drawString(72, 720, "Launch is in May."); c.save()
    assert "Launch is in May." in u.read_file(p)


def expect_error(fn, words):
    try:
        fn()
        assert False, "should have failed"
    except u.UploadError as e:
        assert words in str(e)


def test_clear_errors():
    con = setup()
    expect_error(lambda: u.upload_file(con, "priya@x.com", "/no/such/file.txt"), "not found")
    expect_error(lambda: u.upload_file(con, "priya@x.com", tmp("a.docx", "x")), "Unsupported")
    expect_error(lambda: u.upload_file(con, "priya@x.com", tmp("e.txt", "  ")), "No text")
    expect_error(lambda: u.upload_file(con, "priya@x.com", tmp("bad.pdf", b"not a pdf", "wb")), "Could not read")
    expect_error(lambda: u.upload_file(con, "nobody@x.com", tmp("a.txt", "x")), "No contact")
    assert con.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 0     # nothing half-added


if __name__ == "__main__":
    for k, v in sorted(globals().items()):
        if k.startswith("test_"):
            v(); print("ok  ", k)
