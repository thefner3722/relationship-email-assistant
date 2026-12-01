"""Build the evaluation database from scratch: Enron emails, the 67 M2 contacts, and the three people
who used two addresses merged into one contact each.

Usage: python build_eval_db.py path/to/messages.jsonl path/to/contacts.jsonl [out.db]
Rebuilding gives the same database every time.
"""
import os, sys
import db, load_enron, contacts_in

MERGES = [("kevin.moore@enron.com", "g..moore@enron.com"),
          ("mike.roberts@enron.com", "a..roberts@enron.com"),
          ("julie@lacima.co.uk", "julie@lacimagroup.com")]


def build(messages, contacts, out="enron_eval.db"):
    """Build the Enron evaluation database from the processed messages and contacts files."""
    if os.path.exists(out):
        os.remove(out)
    con = db.connect(out)
    emails, skipped = load_enron.load(con, messages)
    n_contacts = contacts_in.load_enron_contacts(con, contacts)
    for keep, other in MERGES:
        contacts_in.merge(con, db.contact_id_for(con, other), db.contact_id_for(con, keep))
    people = con.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]
    return {"emails": emails, "skipped_no_date": skipped, "contact_entries": n_contacts, "people": people}


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__); sys.exit(1)
    print(build(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "enron_eval.db"))
