"""Add and remove uploads.

read_file(path)               -> text of a .pdf, .txt or .md file (raises UploadError with a clear message)
upload_file(con, contact, path) -> adds the file's text to a contact; contact is an email address
The command line below and the graphic client both call upload_file.

Usage:
  python uploads_in.py add    priya@x.com  path/to/brief.pdf  [db_path]
  python uploads_in.py remove <upload id>                     [db_path]
"""
import os, sys
import db

MAX_BYTES = 10 * 1024 * 1024        # refuse files over 10 MB


class UploadError(Exception):
    """An upload was rejected."""
    pass


def read_file(path):
    """Read a text, PDF or Word file as plain text; raises UploadError if missing or too large."""
    if not os.path.isfile(path):
        raise UploadError(f"File not found: {path}")
    if os.path.getsize(path) > MAX_BYTES:
        raise UploadError("File is larger than 10 MB")
    ext = os.path.splitext(path)[1].lower()
    if ext in (".txt", ".md"):
        with open(path, "rb") as f:
            raw = f.read()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
    elif ext == ".pdf":
        from pypdf import PdfReader
        try:
            text = "\n".join((p.extract_text() or "") for p in PdfReader(path).pages)
        except Exception:
            raise UploadError("Could not read this PDF (damaged or password protected)")
    else:
        raise UploadError(f"Unsupported file type '{ext}'. Use .pdf, .txt or .md")
    if not text.strip():
        raise UploadError("No text found in this file (a scanned PDF has no text layer)")
    return text.strip()


def upload_file(con, contact_address, path, created_at=None):
    """Read a file and store its text for a contact."""
    cid = db.contact_id_for(con, contact_address)
    if cid is None:
        raise UploadError(f"No contact with address {contact_address}")
    text = read_file(path)
    return db.add_upload(con, cid, os.path.basename(path), text, created_at=created_at)


if __name__ == "__main__":
    a = sys.argv[1:]
    try:
        if len(a) >= 3 and a[0] == "add":
            con = db.connect(a[3] if len(a) > 3 else db.default_path())
            print("added upload", upload_file(con, a[1], a[2]))
        elif len(a) >= 2 and a[0] == "remove":
            con = db.connect(a[2] if len(a) > 2 else db.default_path())
            db.remove_upload(con, int(a[1])); print("removed upload", a[1])
        else:
            print(__doc__)
    except UploadError as e:
        print("Error:", e); sys.exit(1)
