"""Put one golden case's context into a copy of the database.

Each golden case carries its own rules, memory facts and commitments (the M2 context_profile).
They differ from case to case, even for the same contact, so they never go into the shared database.
Instead each case gets its own in-memory copy of the evaluation database, and this module fills that copy.
The system under test then reads its sources through db.py exactly as it does in real use.

Everything is stored as known one second before the case's incoming email, so the no-peeking cutoff
(strictly before the incoming date) lets the case see it and nothing later.
"""
import sqlite3
from datetime import datetime, timedelta
import db
from load_enron import to_iso


def case_cutoff(case):
    """The no-peeking cutoff for a case: the date of the incoming email."""
    return to_iso(case["incoming"]["date"])


def known_at(case):
    """When the case's context counts as known: one second before the cutoff."""
    return (datetime.fromisoformat(case_cutoff(case)) - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S")


def copy_db(path):
    """A private in-memory copy of a database file (one per case)."""
    src = sqlite3.connect(path)
    dst = db.connect()
    src.backup(dst)
    src.close()
    dst.row_factory = sqlite3.Row
    return dst


def contact_rule_text(profile):
    """Compose a contact's rules text from a golden-set context profile."""
    parts = [profile.get("standing_instructions", "").strip()]
    if profile.get("style_guide"):
        parts.append("Style: " + profile["style_guide"].strip())
    if profile.get("relationship_objective"):
        parts.append("Objective: " + profile["relationship_objective"].strip())
    return "\n\n".join(p for p in parts if p)


def apply_case(con, case):
    """Load the case's rules, memory facts, commitments and resolved items. Returns the contact id."""
    cid = db.contact_id_for(con, case["contact"])
    if cid is None:
        raise ValueError(f"Golden case {case['id']}: no contact with address {case['contact']}")
    at, p = known_at(case), case["context_profile"]
    if p.get("global_instructions"):
        db.set_global_rules(con, p["global_instructions"], effective_from=at)
    text = contact_rule_text(p)
    if text:
        db.set_contact_rules(con, cid, text, effective_from=at)
    for fact in p.get("memory_facts", []):
        db.add_memory_fact(con, cid, at, fact)                      # no source email in M2
    for text in case.get("commitments_in_history", []):
        db.add_commitment(con, cid, text, direction="unknown", opened_at=at)
    for text in case.get("resolved_items", []):
        k = db.add_commitment(con, cid, text, direction="unknown", opened_at=at)
        db.resolve_commitment(con, k, resolved_at=at)
    return cid
