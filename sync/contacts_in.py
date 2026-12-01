"""Add, change, list and delete contacts.

Usage:
  python contacts_in.py add      priya@x.com "Priya Rao"        [db_path]
  python contacts_in.py address  priya@x.com priya.old@y.com ["Name used there"]   (give a contact another address)
  python contacts_in.py write    bob@x.com [--same-as priya@x.com]   (start an email: provisional contact, or assign to someone you know)
  python contacts_in.py assign   <contact id> priya@x.com      (before sending: this provisional contact is someone you know)
  python contacts_in.py sent     <contact id>                  (the email was sent: make permanent, ask only if someone similar exists)
  python contacts_in.py expire                                 (delete provisional contacts older than 7 days)
  python contacts_in.py merge    keep@x.com other@y.com [db]   (the second address's contact is merged into the first)
  python contacts_in.py list                                     [db_path]
  python contacts_in.py delete   priya@x.com --confirm           (removes the contact and everything of theirs, but not the emails)
  python contacts_in.py load-enron path/to/contacts.jsonl        (the M2 contacts file)
The graphic client calls the same functions.
"""
import difflib, json, re, sys
import db


class ContactError(Exception):
    """A contact command was given bad input."""
    pass


def add(con, address, name=None):
    """Add a contact by address; raises ContactError if the address is not an email address."""
    if not address or "@" not in address:
        raise ContactError(f"'{address}' is not an email address")
    return db.add_contact(con, address, name=name)


def add_address(con, contact_address, new_address, name=None):
    """Add another address to an existing contact."""
    cid = db.contact_id_for(con, contact_address)
    if cid is None:
        raise ContactError(f"No contact with address {contact_address}")
    if "@" not in (new_address or ""):
        raise ContactError(f"'{new_address}' is not an email address")
    owner = db.contact_id_for(con, new_address)
    if owner is not None and owner != cid:
        raise ContactError(f"{new_address} already belongs to another contact")
    db.add_address(con, cid, new_address, name)
    return cid


def _name_key(name):
    """A name reduced to its comparable words: quotes removed, "Last, First" turned around,
    middle initials dropped, case ignored. "Kevin G Moore" and "Moore, Kevin G." give the same key."""
    n = (name or "").replace('"', "").strip()
    if "," in n:
        last, _, first = n.partition(",")
        n = f"{first} {last}"
    words = [w for w in re.sub(r"[^a-z ]", " ", n.lower()).split() if len(w) > 1]
    return " ".join(sorted(words)) if len(words) >= 2 else ""


def find_matches(con, address, name=None):
    """Existing contacts this new address could belong to, each with the reason.
    Reasons, strongest first: typo (a near copy of a known address), same name, similar name before the @."""
    address = db._norm(address)
    local = address.split("@")[0]
    found = {}
    rows = con.execute("SELECT ca.contact_id, ca.address, ca.name AS aname, c.name AS cname "
                       "FROM contact_addresses ca JOIN contacts c ON c.id = ca.contact_id").fetchall()
    for r in rows:
        if difflib.SequenceMatcher(None, address, r["address"]).ratio() >= 0.88:
            found.setdefault(r["contact_id"], ("typo", r["address"]))
    for r in rows:
        if r["contact_id"] in found:
            continue
        if name and _name_key(name) and _name_key(name) in (_name_key(r["aname"]), _name_key(r["cname"])):
            found[r["contact_id"]] = ("same name", r["address"])
        elif difflib.SequenceMatcher(None, local, r["address"].split("@")[0]).ratio() >= 0.8:
            found[r["contact_id"]] = ("similar address", r["address"])
    order = {"typo": 0, "same name": 1, "similar address": 2}
    return sorted(((cid, why, addr) for cid, (why, addr) in found.items()), key=lambda x: order[x[1]])


def start_writing(con, address, name=None, same_as=None):
    """You start an email to an address. Never asks anything.
    - known contact: that contact
    - same_as (you assign it by hand to an existing contact): the address joins that contact
    - otherwise: a provisional contact, so you can draft, but nothing permanent is created before the email is sent."""
    if not address or "@" not in address:
        raise ContactError(f"'{address}' is not an email address")
    cid = db.contact_id_for(con, address)
    if cid is not None:
        return cid
    if same_as is not None:
        target = db.contact_id_for(con, same_as)
        if target is None:
            raise ContactError(f"No contact with address {same_as}")
        db.add_address(con, target, address, name)
        return target
    return db.add_contact(con, address, name=name, status="provisional")


def fix_address(con, contact_id, wrong, right):
    """Correct a mistyped address on a provisional contact, so retyping never makes a second contact."""
    row = con.execute("SELECT status FROM contacts WHERE id=?", (contact_id,)).fetchone()
    if row is None or row["status"] != "provisional":
        raise ContactError("Only a provisional contact's address can be corrected")
    if "@" not in (right or ""):
        raise ContactError(f"'{right}' is not an email address")
    owner = db.contact_id_for(con, right)
    if owner is not None and owner != contact_id:
        raise ContactError(f"{right} already belongs to another contact")
    con.execute("UPDATE contact_addresses SET address=? WHERE contact_id=? AND address=?",
                (db._norm(right), contact_id, db._norm(wrong)))
    con.commit()


def merge(con, from_id, into_id):
    """Move everything of one contact to another and remove the first. Emails are not touched.
    If the target already has rules, its rules stay and the other contact's rules are dropped."""
    if con.execute("SELECT 1 FROM rule_versions WHERE contact_id=?", (into_id,)).fetchone():
        con.execute("DELETE FROM rule_versions WHERE contact_id=?", (from_id,))      # the known contact's rules win
    for table in ("rule_versions", "uploads", "chat_sessions", "memory_facts", "commitments", "contact_addresses"):
        con.execute(f"UPDATE {table} SET contact_id=? WHERE contact_id=?", (into_id, from_id))
    con.execute("DELETE FROM contacts WHERE id=?", (from_id,))
    con.commit()


def assign_now(con, provisional_id, into_address):
    """Before sending: you say this provisional contact is someone you know. It merges at once,
    so the draft immediately uses that person's rules, history and uploads. Returns the known contact's id."""
    row = con.execute("SELECT status FROM contacts WHERE id=?", (provisional_id,)).fetchone()
    if row is None or row["status"] != "provisional":
        raise ContactError("Only a provisional contact can be assigned to someone")
    target = db.contact_id_for(con, into_address)
    if target is None:
        raise ContactError(f"No contact with address {into_address}")
    merge(con, provisional_id, target)
    return target


def on_sent(con, contact_id, ask=input):
    """The email was sent. Makes a provisional contact permanent, checking first whether it is someone you know.
    Returns the permanent contact id (the provisional one may have been merged into an existing contact)."""
    row = con.execute("SELECT * FROM contacts WHERE id=?", (contact_id,)).fetchone()
    if row is None:
        raise ContactError("No such contact")
    if row["status"] == "active":
        return contact_id
    address = db.addresses(con, contact_id)[0]
    for other, why, addr in find_matches(con, address, row["name"]):
        if other == contact_id or con.execute("SELECT status FROM contacts WHERE id=?", (other,)).fetchone()["status"] != "active":
            continue
        label = {"typo": f"{address} is very close to {addr}. Same person?",
                 "same name": f"{address} has the same name as the contact with {addr}. Same person?",
                 "similar address": f"{address} looks like {addr}. Same person?"}[why]
        if ask(f"{label} [y/n] ").strip().lower() == "y":
            merge(con, contact_id, other)
            return other
    con.execute("UPDATE contacts SET status='active' WHERE id=?", (contact_id,))
    con.commit()
    return contact_id


def discard(con, contact_id):
    """Drop a provisional contact (you decided not to send)."""
    con.execute("DELETE FROM contacts WHERE id=? AND status='provisional'", (contact_id,))
    con.commit()


def expire_provisional(con, days=7, now=None):
    """Delete provisional contacts older than N days that were never sent. Returns how many."""
    from datetime import datetime, timedelta
    cutoff = (datetime.fromisoformat(now or db._now()) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    n = con.execute("DELETE FROM contacts WHERE status='provisional' AND created_at < ?", (cutoff,)).rowcount
    con.commit()
    return n


def listing(con):
    """All active contacts as (id, name, addresses) tuples."""
    out = []
    for c in con.execute("SELECT * FROM contacts WHERE status='active' ORDER BY id"):
        out.append((c["id"], c["name"], db.addresses(con, c["id"])))
    return out


def delete(con, address, confirm=False):
    """Delete a contact by address; requires confirm=True."""
    cid = db.contact_id_for(con, address)
    if cid is None:
        raise ContactError(f"No contact with address {address}")
    if not confirm:
        raise ContactError("Deleting removes their rules, uploads, chats, memory and commitments. Add --confirm to go ahead")
    con.execute("DELETE FROM contacts WHERE id=?", (cid,)); con.commit()


def load_enron_contacts(con, path):
    """contacts.jsonl from M2: one row per contact with address and name."""
    n = 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            c = json.loads(line)
            add(con, c["address"], (c.get("name") or "").replace('"', "").strip() or None)
            n += 1
    return n


if __name__ == "__main__":
    a = sys.argv[1:]
    try:
        if len(a) >= 2 and a[0] == "add":
            con = db.connect(a[3] if len(a) > 3 else db.default_path()); print("contact", add(con, a[1], a[2] if len(a) > 2 else None))
        elif len(a) >= 3 and a[0] == "address":
            con = db.connect(db.default_path()); add_address(con, a[1], a[2], a[3] if len(a) > 3 else None); print("added")
        elif len(a) >= 2 and a[0] == "write":
            same = a[a.index("--same-as") + 1] if "--same-as" in a else None
            print("contact", start_writing(db.connect(db.default_path()), a[1], None, same))
        elif len(a) >= 3 and a[0] == "merge":
            con = db.connect(a[3] if len(a) > 3 else db.default_path())
            keep, other = db.contact_id_for(con, a[1]), db.contact_id_for(con, a[2])
            if keep is None or other is None:
                raise ContactError("Both addresses must belong to contacts")
            if keep == other:
                raise ContactError("Both addresses already belong to the same contact")
            merge(con, other, keep); print("merged into contact", keep)
        elif len(a) >= 3 and a[0] == "assign":
            print("contact", assign_now(db.connect(db.default_path()), int(a[1]), a[2]))
        elif len(a) >= 2 and a[0] == "sent":
            print("contact", on_sent(db.connect(db.default_path()), int(a[1])))
        elif a[:1] == ["expire"]:
            print("removed", expire_provisional(db.connect(db.default_path())))
        elif a[:1] == ["list"]:
            for cid, name, addrs in listing(db.connect(a[1] if len(a) > 1 else db.default_path())):
                print(cid, name or "-", ", ".join(addrs))
        elif len(a) >= 2 and a[0] == "delete":
            delete(db.connect(db.default_path()), a[1], "--confirm" in a); print("deleted")
        elif len(a) >= 2 and a[0] == "load-enron":
            print("contacts loaded:", load_enron_contacts(db.connect(a[2] if len(a) > 2 else db.default_path()), a[1]))
        else:
            print(__doc__)
    except ContactError as e:
        print("Error:", e); sys.exit(1)
