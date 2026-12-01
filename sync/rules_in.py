"""Set and show rules. Every set adds a new dated version; old versions are kept.

Usage:
  python rules_in.py set-contact priya@x.com "Warm, never promise dates."   [db_path]
  python rules_in.py set-contact priya@x.com @rules.txt                      (text from a file)
  python rules_in.py set-global  "No emojis."                                [db_path]
  python rules_in.py show priya@x.com | show-global
The graphic client calls the same functions.
"""
import os, sys
import db


class RulesError(Exception):
    """A rules command was given bad input."""
    pass


def _text(value):
    """The rules text itself, or the contents of a file when the value starts with '@'."""
    if value.startswith("@"):
        path = value[1:]
        if not os.path.isfile(path):
            raise RulesError(f"File not found: {path}")
        value = open(path, encoding="utf-8").read()
    value = value.strip()
    if not value:
        raise RulesError("Rules text is empty. To clear rules, set them to a single dash.")
    return "" if value == "-" else value


def set_contact(con, contact_address, value, effective_from=None):
    """Set a contact's rules from text or a file."""
    cid = db.contact_id_for(con, contact_address)
    if cid is None:
        raise RulesError(f"No contact with address {contact_address}")
    db.set_contact_rules(con, cid, _text(value), effective_from)


def set_global(con, value, effective_from=None):
    """Set the global rules from text or a file."""
    db.set_global_rules(con, _text(value), effective_from)


def show_contact(con, contact_address):
    """A contact's current rules text."""
    cid = db.contact_id_for(con, contact_address)
    if cid is None:
        raise RulesError(f"No contact with address {contact_address}")
    return db.contact_rules(con, cid)


if __name__ == "__main__":
    a = sys.argv[1:]
    try:
        if len(a) >= 3 and a[0] == "set-contact":
            set_contact(db.connect(a[3] if len(a) > 3 else db.default_path()), a[1], a[2]); print("saved")
        elif len(a) >= 2 and a[0] == "set-global":
            set_global(db.connect(a[2] if len(a) > 2 else db.default_path()), a[1]); print("saved")
        elif len(a) >= 2 and a[0] == "show":
            print(show_contact(db.connect(a[2] if len(a) > 2 else db.default_path()), a[1]) or "(no rules)")
        elif a[:1] == ["show-global"]:
            print(db.global_rules(db.connect(a[1] if len(a) > 1 else db.default_path())) or "(no rules)")
        else:
            print(__doc__)
    except RulesError as e:
        print("Error:", e); sys.exit(1)
