"""SQLite store for the relationship email assistant (M3 alpha).

One database file holds: contacts (many addresses each), dated rule versions, emails from every source,
who took part in each email, chat sessions, uploads, memory facts, commitments and a cost log.
Pool rule: a contact's emails are those where the contact is sender, recipient or CC.
No peeking: every read takes a `before` date, and only emails dated earlier are returned.
"""
import json
import sqlite3
from datetime import datetime, timezone

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS contacts (
    id          INTEGER PRIMARY KEY,
    name        TEXT,                          -- display name
    created_at  TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('provisional', 'active')),
                                               -- provisional: you started writing, nothing sent yet
    commitments_checked_at TEXT                -- marker: emails up to this date have been read for commitments
);

CREATE TABLE IF NOT EXISTS contact_addresses (     -- one contact, many addresses and names
    id          INTEGER PRIMARY KEY,
    contact_id  INTEGER NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
    address     TEXT NOT NULL UNIQUE,          -- lower-case
    name        TEXT                           -- name used with this address
);

CREATE TABLE IF NOT EXISTS rule_versions (         -- contact rules and global rules, kept by date
    id             INTEGER PRIMARY KEY,
    contact_id     INTEGER REFERENCES contacts(id) ON DELETE CASCADE,   -- NULL = global rules
    text           TEXT NOT NULL,
    effective_from TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS emails (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL CHECK (source IN ('enron', 'gmail')),
    message_id  TEXT NOT NULL,                 -- id from the source
    thread_id   TEXT,
    sent_at     TEXT NOT NULL,                 -- ISO date or datetime
    subject     TEXT NOT NULL DEFAULT '',
    body        TEXT NOT NULL DEFAULT '',
    UNIQUE (source, message_id)
);
CREATE INDEX IF NOT EXISTS idx_emails_thread ON emails (thread_id);
CREATE INDEX IF NOT EXISTS idx_emails_date   ON emails (sent_at);

CREATE TABLE IF NOT EXISTS participants (
    email_id    INTEGER NOT NULL REFERENCES emails(id) ON DELETE CASCADE,
    address     TEXT NOT NULL,                 -- lower-case
    name        TEXT,                          -- display name as written on this email
    role        TEXT NOT NULL CHECK (role IN ('from', 'to', 'cc')),
    PRIMARY KEY (email_id, address, role)
);
CREATE INDEX IF NOT EXISTS idx_participants_addr ON participants (address);

CREATE TABLE IF NOT EXISTS chat_sessions (         -- one session per email thread; a new one can be started
    id          INTEGER PRIMARY KEY,
    contact_id  INTEGER NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
    thread_id   TEXT,
    started_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id          INTEGER PRIMARY KEY,
    session_id  INTEGER NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
    role        TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content     TEXT NOT NULL,
    is_draft    INTEGER NOT NULL DEFAULT 0,    -- 1 when this message is an email draft
    prompt_copy TEXT,                          -- drafts only: frozen copy of the exact context sent (the audit)
    approved    INTEGER NOT NULL DEFAULT 0,    -- drafts only: 1 once saved to Gmail
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS uploads (
    id          INTEGER PRIMARY KEY,
    contact_id  INTEGER NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
    filename    TEXT NOT NULL,
    text        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    removed_at  TEXT                           -- date it was removed; empty while in use
);

CREATE TABLE IF NOT EXISTS embeddings (
    email_id    INTEGER NOT NULL REFERENCES emails(id) ON DELETE CASCADE,
    model       TEXT NOT NULL,
    vector      BLOB NOT NULL,                 -- float32 array
    PRIMARY KEY (email_id, model)
);

CREATE TABLE IF NOT EXISTS memory_facts (          -- one row per fact, each traceable to its email
    id              INTEGER PRIMARY KEY,
    contact_id      INTEGER NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
    as_of           TEXT NOT NULL,             -- date the fact became known (the date of its email)
    fact            TEXT NOT NULL,             -- the fact, in the model's words
    source_text     TEXT,                      -- exact text copied from the source (a passage or the whole thing)
    source_email_id        INTEGER REFERENCES emails(id) ON DELETE SET NULL,         -- exactly one of these three is filled,
    source_chat_message_id INTEGER REFERENCES chat_messages(id) ON DELETE SET NULL,  -- or none for facts imported from M2
    source_upload_id       INTEGER REFERENCES uploads(id) ON DELETE SET NULL,        -- (or after the source was deleted)
    removed_at      TEXT,                      -- date it stopped being true or was removed; empty while in force
    CHECK ((source_email_id IS NOT NULL) + (source_chat_message_id IS NOT NULL) + (source_upload_id IS NOT NULL) <= 1)
);

CREATE TABLE IF NOT EXISTS labels (                -- Gmail labels = the folders of the mailbox (display only)
    id    TEXT PRIMARY KEY,                    -- Gmail's label id (INBOX, SENT, Label_12, ...)
    name  TEXT NOT NULL,                       -- 'Career', 'Personal Admin/Taxes'
    type  TEXT NOT NULL DEFAULT 'user'
);

CREATE TABLE IF NOT EXISTS email_labels (
    email_id  INTEGER NOT NULL REFERENCES emails(id) ON DELETE CASCADE,
    label_id  TEXT NOT NULL,
    PRIMARY KEY (email_id, label_id)
);
CREATE INDEX IF NOT EXISTS idx_email_labels_label ON email_labels (label_id);

CREATE TABLE IF NOT EXISTS commitments (
    id                INTEGER PRIMARY KEY,
    contact_id        INTEGER NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
    direction         TEXT NOT NULL DEFAULT 'owed_by_me' CHECK (direction IN ('owed_by_me','owed_to_me','unknown')),   -- unknown: M2 text has no direction
    text              TEXT NOT NULL,
    opened_at         TEXT NOT NULL,           -- date it was made (the date of its source)
    opened_email_id        INTEGER REFERENCES emails(id) ON DELETE SET NULL,         -- what made it: at most one of these three
    opened_chat_message_id INTEGER REFERENCES chat_messages(id) ON DELETE SET NULL,  -- (none for commitments imported from M2)
    opened_upload_id       INTEGER REFERENCES uploads(id) ON DELETE SET NULL,
    pending_at        TEXT,                    -- critic saw a draft that fulfils it
    resolved_at       TEXT,                    -- date it was fulfilled
    resolved_email_id        INTEGER REFERENCES emails(id) ON DELETE SET NULL,         -- what fulfilled it: at most one of these three
    resolved_chat_message_id INTEGER REFERENCES chat_messages(id) ON DELETE SET NULL,
    resolved_upload_id       INTEGER REFERENCES uploads(id) ON DELETE SET NULL,
    CHECK ((opened_email_id IS NOT NULL) + (opened_chat_message_id IS NOT NULL) + (opened_upload_id IS NOT NULL) <= 1),
    CHECK ((resolved_email_id IS NOT NULL) + (resolved_chat_message_id IS NOT NULL) + (resolved_upload_id IS NOT NULL) <= 1)
);

CREATE TABLE IF NOT EXISTS draft_edits (           -- the critic's proposed changes to one draft, waiting for you
    id          INTEGER PRIMARY KEY,
    draft_id    INTEGER NOT NULL REFERENCES chat_messages(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    old_text    TEXT NOT NULL,                 -- exact text in the draft
    new_text    TEXT NOT NULL,
    reason      TEXT,
    status      TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'rejected'))
);

CREATE TABLE IF NOT EXISTS email_html (            -- the original HTML of an email, for display only (the assistant reads the plain text)
    email_id    INTEGER PRIMARY KEY REFERENCES emails(id) ON DELETE CASCADE,
    html        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS draft_gmail (           -- a draft saved to Gmail after you approved it (nothing is ever sent)
    message_id      INTEGER PRIMARY KEY REFERENCES chat_messages(id) ON DELETE CASCADE,
    gmail_draft_id  TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS request_log (
    id            INTEGER PRIMARY KEY,
    message_id    INTEGER REFERENCES chat_messages(id) ON DELETE SET NULL,   -- the draft or reply this call produced
    kind          TEXT NOT NULL,               -- draft, critic, memory, embed, rerank, search
    model         TEXT,
    input_tokens  INTEGER, output_tokens INTEGER,
    latency_ms    INTEGER,
    cost_usd      REAL,
    error         TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trace_steps (           -- one row per step of one draft request (M4): what happened, in order
    id          INTEGER PRIMARY KEY,
    trace_id    TEXT NOT NULL,                 -- the same for every step of one request
    message_id  INTEGER REFERENCES chat_messages(id) ON DELETE SET NULL,   -- the draft the request produced (empty if it failed)
    step        TEXT NOT NULL,                 -- request, commitments_update, retrieval, context, model_call, search_tool, output, error
    ms          INTEGER NOT NULL,              -- milliseconds since the request started
    detail      TEXT,                          -- JSON: counts, ids, model, tokens. No email text.
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS trace_steps_by_message ON trace_steps(message_id);
"""


def default_path():
    """The database every command uses unless told otherwise: the ASSISTANT_DB setting, or assistant.db."""
    import os
    return os.environ.get("ASSISTANT_DB", "assistant.db")


def connect(path=":memory:"):
    """Open the SQLite database (WAL mode for files) and create the schema if needed."""
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    if path != ":memory:":
        con.execute("PRAGMA journal_mode=WAL")          # the background Gmail sync and the web page use the file at the same time
    con.execute("PRAGMA busy_timeout=30000")
    con.executescript(SCHEMA)
    return con


def _norm(addr):
    """Normalise an email address: strip and lower-case."""
    return addr.strip().lower()


def _now():
    """Current UTC time as an ISO string without timezone suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def add_contact(con, address, name=None, rules="", status="active"):
    """Create a contact from its first address, or return the existing one."""
    address = _norm(address)
    row = con.execute("SELECT contact_id FROM contact_addresses WHERE address=?", (address,)).fetchone()
    if row:
        return row["contact_id"]
    cid = con.execute("INSERT INTO contacts (name, created_at, status) VALUES (?,?,?)", (name, _now(), status)).lastrowid
    con.execute("INSERT INTO contact_addresses (contact_id, address, name) VALUES (?,?,?)", (cid, address, name))
    con.commit()
    if rules:
        set_contact_rules(con, cid, rules)
    return cid


def add_address(con, contact_id, address, name=None):
    """Give a contact another email address (and the name used with it)."""
    con.execute("INSERT OR IGNORE INTO contact_addresses (contact_id, address, name) VALUES (?,?,?)",
                (contact_id, _norm(address), name))
    con.commit()


def addresses(con, contact_id):
    """All addresses of a contact, in insertion order."""
    return [r["address"] for r in con.execute(
        "SELECT address FROM contact_addresses WHERE contact_id=? ORDER BY id", (contact_id,))]


def contact_id_for(con, address):
    """Contact id for an address, or None."""
    row = con.execute("SELECT contact_id FROM contact_addresses WHERE address=?", (_norm(address),)).fetchone()
    return row["contact_id"] if row else None


def set_contact_rules(con, contact_id, rules, effective_from=None):
    """Store a new version of a contact's rules, effective from now unless given."""
    con.execute("INSERT INTO rule_versions (contact_id, text, effective_from) VALUES (?,?,?)",
                (contact_id, rules, effective_from or _now()))
    con.commit()


def set_global_rules(con, rules, effective_from=None):
    """Store a new version of the global rules, effective from now unless given."""
    con.execute("INSERT INTO rule_versions (contact_id, text, effective_from) VALUES (NULL,?,?)",
                (rules, effective_from or _now()))
    con.commit()


def _rules_as_of(con, contact_id, at):
    """The rules text (contact or global) that was in force at a given time."""
    sql = "SELECT text FROM rule_versions WHERE contact_id IS ?"
    args = [contact_id]
    if at is not None:
        sql += " AND effective_from <= ?"
        args.append(at)
    row = con.execute(sql + " ORDER BY effective_from DESC, id DESC LIMIT 1", args).fetchone()
    return row["text"] if row else ""


def contact_rules(con, contact_id, at=None):
    """The rules in force at a date (latest if no date given)."""
    return _rules_as_of(con, contact_id, at)


def global_rules(con, at=None):
    """The global rules in force now, or at the given time."""
    return _rules_as_of(con, None, at)


def add_email(con, source, message_id, sent_at, sender, to=(), cc=(), subject="", body="", thread_id=None,
              sender_name=None, names=None):
    """Insert one email with its participants. `names` maps address -> display name (optional).
    Loading the same email twice does nothing."""
    names = {_norm(k): v for k, v in (names or {}).items()}
    cur = con.execute(
        "INSERT OR IGNORE INTO emails (source, message_id, thread_id, sent_at, subject, body) VALUES (?,?,?,?,?,?)",
        (source, message_id, thread_id, sent_at, subject, body))
    if cur.rowcount == 0:
        return con.execute("SELECT id FROM emails WHERE source=? AND message_id=?",
                           (source, message_id)).fetchone()["id"]
    email_id = cur.lastrowid
    rows = [(email_id, _norm(sender), sender_name or names.get(_norm(sender)), "from")]
    rows += [(email_id, _norm(a), names.get(_norm(a)), "to") for a in to]
    rows += [(email_id, _norm(a), names.get(_norm(a)), "cc") for a in cc]
    con.executemany("INSERT OR IGNORE INTO participants (email_id, address, name, role) VALUES (?,?,?,?)", rows)
    con.commit()
    return email_id


def contact_pool(con, address, before=None):
    """All emails where the contact is sender, recipient or CC, oldest first.
    Covers every address the contact has. `before` is the no-peeking cutoff."""
    cid = contact_id_for(con, address)
    addrs = addresses(con, cid) if cid else [_norm(address)]
    sql = ("SELECT DISTINCT e.* FROM emails e JOIN participants p ON p.email_id = e.id "
           "WHERE p.address IN (%s)" % ",".join("?" * len(addrs)))
    args = list(addrs)
    if before is not None:
        sql += " AND e.sent_at < ?"
        args.append(before)
    sql += " ORDER BY e.sent_at, e.id"
    return con.execute(sql, args).fetchall()


def thread(con, thread_id, before=None):
    """All emails in a thread, oldest first, optionally only those sent before a time."""
    sql = "SELECT * FROM emails WHERE thread_id = ?"
    args = [thread_id]
    if before is not None:
        sql += " AND sent_at < ?"
        args.append(before)
    return con.execute(sql + " ORDER BY sent_at, id", args).fetchall()


def session_for_thread(con, contact_id, thread_id):
    """Continue the latest session on this thread, or start the first one."""
    row = con.execute("SELECT id FROM chat_sessions WHERE contact_id=? AND thread_id IS ? "
                      "ORDER BY id DESC LIMIT 1", (contact_id, thread_id)).fetchone()
    return row["id"] if row else start_session(con, contact_id, thread_id)


def start_session(con, contact_id, thread_id=None):
    """Always starts a new session, even if the thread already has one."""
    cur = con.execute("INSERT INTO chat_sessions (contact_id, thread_id, started_at) VALUES (?,?,?)",
                      (contact_id, thread_id, _now()))
    con.commit()
    return cur.lastrowid


def add_chat(con, session_id, role, content, created_at=None, is_draft=False, prompt_copy=None):
    """Insert a chat message (optionally a draft) into a session and return its id."""
    cur = con.execute("INSERT INTO chat_messages (session_id, role, content, is_draft, prompt_copy, created_at) VALUES (?,?,?,?,?,?)",
                      (session_id, role, content, int(is_draft), prompt_copy, created_at or _now()))
    con.commit()
    return cur.lastrowid


def chat_messages(con, session_id):
    """All messages of a chat session, in order."""
    return con.execute("SELECT * FROM chat_messages WHERE session_id=? ORDER BY id", (session_id,)).fetchall()


def past_chats(con, contact_id, before=None):
    """All chat messages for a contact, oldest first, dated before the cutoff."""
    sql = ("SELECT m.*, s.thread_id FROM chat_messages m JOIN chat_sessions s ON s.id = m.session_id "
           "WHERE s.contact_id = ?")
    args = [contact_id]
    if before is not None:
        sql += " AND m.created_at < ?"
        args.append(before)
    return con.execute(sql + " ORDER BY m.created_at, m.id", args).fetchall()


def add_upload(con, contact_id, filename, text, created_at=None):
    """Store an uploaded file's text for a contact and return its id."""
    cur = con.execute("INSERT INTO uploads (contact_id, filename, text, created_at) VALUES (?,?,?,?)",
                      (contact_id, filename, text, created_at or _now()))
    con.commit()
    return cur.lastrowid


def remove_upload(con, upload_id, removed_at=None):
    """Retire an upload from a date on. Earlier cutoffs still see it."""
    con.execute("UPDATE uploads SET removed_at=? WHERE id=?", (removed_at or _now(), upload_id))
    con.commit()


def erase_upload(con, upload_id):
    """Hard delete, for when the upload must not exist at all."""
    con.execute("DELETE FROM uploads WHERE id=?", (upload_id,))
    con.commit()


def uploads(con, contact_id, before=None):
    """Uploads in use at the cutoff (no peeking): added before it and not yet removed."""
    sql, args = "SELECT * FROM uploads WHERE contact_id=?", [contact_id]
    if before is not None:
        sql += " AND created_at < ? AND (removed_at IS NULL OR removed_at >= ?)"
        args += [before, before]
    else:
        sql += " AND removed_at IS NULL"
    return con.execute(sql + " ORDER BY created_at, id", args).fetchall()


def add_memory_fact(con, contact_id, as_of, fact, source_text=None, source_email_id=None,
                    source_chat_message_id=None, source_upload_id=None):
    """One fact, the exact text it came from, and the one source it came from (email, chat message or upload)."""
    cur = con.execute("INSERT INTO memory_facts (contact_id, as_of, fact, source_text, source_email_id, "
                      "source_chat_message_id, source_upload_id) VALUES (?,?,?,?,?,?,?)",
                      (contact_id, as_of, fact, source_text, source_email_id, source_chat_message_id, source_upload_id))
    con.commit()
    return cur.lastrowid


def memory_facts(con, contact_id, before=None):
    """Facts in force at the cutoff (no peeking): dated before it and not yet removed."""
    sql, args = "SELECT * FROM memory_facts WHERE contact_id=?", [contact_id]
    if before is not None:
        sql += " AND as_of < ? AND (removed_at IS NULL OR removed_at >= ?)"
        args += [before, before]
    else:
        sql += " AND removed_at IS NULL"
    return con.execute(sql + " ORDER BY as_of, id", args).fetchall()


def remove_memory_fact(con, fact_id, removed_at=None):
    """Retire a fact from a date on. Earlier cutoffs still see it."""
    con.execute("UPDATE memory_facts SET removed_at=? WHERE id=?", (removed_at or _now(), fact_id))
    con.commit()


def erase_memory_fact(con, fact_id):
    """Hard delete, for when the fact must not exist at all."""
    con.execute("DELETE FROM memory_facts WHERE id=?", (fact_id,))
    con.commit()


def _source_date(con, email_id, chat_message_id, upload_id):
    """The date of the email, chat message or upload a commitment event points to."""
    for table, col, key in (("emails", "sent_at", email_id), ("chat_messages", "created_at", chat_message_id),
                            ("uploads", "created_at", upload_id)):
        if key is not None:
            return con.execute(f"SELECT {col} FROM {table} WHERE id=?", (key,)).fetchone()[0]
    return None


def commitments_marker(con, contact_id):
    """Date up to which this contact's emails were read for commitments (empty = never)."""
    return con.execute("SELECT commitments_checked_at FROM contacts WHERE id=?", (contact_id,)).fetchone()[0]


def set_commitments_marker(con, contact_id, at=None):
    """Record when a contact's emails were last read for commitments."""
    con.execute("UPDATE contacts SET commitments_checked_at=? WHERE id=?", (at or _now(), contact_id))
    con.commit()


def reset_commitments_marker(con, contact_id):
    """Forget the marker, so the next check rereads the whole history."""
    con.execute("UPDATE contacts SET commitments_checked_at=NULL WHERE id=?", (contact_id,))
    con.commit()


def emails_to_check(con, address, marker=None):
    """The contact's emails newer than the marker (all of them when there is no marker), oldest first."""
    return [r for r in contact_pool(con, address) if marker is None or r["sent_at"] > marker]


def add_commitment(con, contact_id, text, opened_email_id=None, direction="owed_by_me",
                   opened_chat_message_id=None, opened_upload_id=None, opened_at=None):
    """A commitment made by an email, a chat message or an upload. Its date is the source's date,
    or the given date when there is no source (M2 imports)."""
    opened_at = _source_date(con, opened_email_id, opened_chat_message_id, opened_upload_id) or opened_at
    if opened_at is None:
        raise ValueError("a commitment needs a source or a date")
    cur = con.execute("INSERT INTO commitments (contact_id, direction, text, opened_at, opened_email_id, "
                      "opened_chat_message_id, opened_upload_id) VALUES (?,?,?,?,?,?,?)",
                      (contact_id, direction, text, opened_at, opened_email_id, opened_chat_message_id, opened_upload_id))
    con.commit()
    return cur.lastrowid


def mark_pending(con, commitment_id, at):
    """Mark an open commitment as pending from the given time."""
    con.execute("UPDATE commitments SET pending_at = ? WHERE id = ? AND resolved_at IS NULL", (at, commitment_id))
    con.commit()


def resolve_commitment(con, commitment_id, resolved_email_id=None, resolved_chat_message_id=None,
                       resolved_upload_id=None, resolved_at=None):
    """Mark a commitment resolved, dated by its source email, chat message, upload or an explicit time."""
    at = _source_date(con, resolved_email_id, resolved_chat_message_id, resolved_upload_id) or resolved_at
    if at is None:
        raise ValueError("resolving needs a source or a date")
    con.execute("UPDATE commitments SET resolved_at=?, resolved_email_id=?, resolved_chat_message_id=?, resolved_upload_id=? WHERE id=?",
                (at, resolved_email_id, resolved_chat_message_id, resolved_upload_id, commitment_id))
    con.commit()


def commitments_as_of(con, contact_id, before):
    """Commitments as they stood on a given date: made before it, with status open, pending or resolved."""
    rows = con.execute("SELECT * FROM commitments WHERE contact_id=? AND opened_at < ? ORDER BY opened_at, id",
                       (contact_id, before)).fetchall()
    out = []
    for r in rows:
        if r["resolved_at"] and r["resolved_at"] < before:
            status = "resolved"
        elif r["pending_at"] and r["pending_at"] < before:
            status = "pending"
        else:
            status = "open"
        out.append({**dict(r), "status": status})
    return out


def save_draft(con, session_id, author, body, prompt_copy=None):
    """A draft is a chat message flagged as a draft. Its version is its place among the session's drafts."""
    role = "assistant" if author == "model" else "user"
    mid = add_chat(con, session_id, role, body, is_draft=True, prompt_copy=prompt_copy)
    v = con.execute("SELECT COUNT(*) FROM chat_messages WHERE session_id=? AND is_draft=1", (session_id,)).fetchone()[0]
    return mid, v


def list_drafts(con, session_id):
    """All drafts in a session, oldest first, each with its version number."""
    rows = con.execute("SELECT * FROM chat_messages WHERE session_id=? AND is_draft=1 ORDER BY id", (session_id,)).fetchall()
    return [{**dict(r), "version": i + 1} for i, r in enumerate(rows)]


def approve_draft(con, message_id):
    """Mark a draft as approved by the user."""
    con.execute("UPDATE chat_messages SET approved=1 WHERE id=? AND is_draft=1", (message_id,))
    con.commit()


def log_request(con, kind, model=None, input_tokens=None, output_tokens=None, latency_ms=None,
                cost_usd=None, error=None, message_id=None):
    """Append one model request (tokens, latency, cost, error) to the request log."""
    con.execute("INSERT INTO request_log (message_id, kind, model, input_tokens, output_tokens, latency_ms, cost_usd, error, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)", (message_id, kind, model, input_tokens, output_tokens, latency_ms, cost_usd, error, _now()))
    con.commit()


def add_trace_step(con, trace_id, step, ms, detail):
    """Append one step of a draft trace with its timing and detail."""
    con.execute("INSERT INTO trace_steps (trace_id, step, ms, detail, created_at) VALUES (?,?,?,?,?)",
                (trace_id, step, ms, json.dumps(detail, ensure_ascii=False, default=str), _now()))
    con.commit()


def link_trace(con, trace_id, message_id):
    """Attach a finished trace to the draft message it produced."""
    con.execute("UPDATE trace_steps SET message_id=? WHERE trace_id=?", (message_id, trace_id))
    con.commit()


def trace_steps(con, message_id=None):
    """The steps of the request that produced one draft, in order. Without a draft id: the steps of the latest request."""
    if message_id is None:
        row = con.execute("SELECT trace_id FROM trace_steps ORDER BY id DESC LIMIT 1").fetchone()
        rows = con.execute("SELECT * FROM trace_steps WHERE trace_id=? ORDER BY id", (row["trace_id"],)).fetchall() if row else []
    else:
        rows = con.execute("SELECT * FROM trace_steps WHERE message_id=? ORDER BY id", (message_id,)).fetchall()
    return [{"trace_id": r["trace_id"], "draft_id": r["message_id"], "step": r["step"], "ms": r["ms"], "at": r["created_at"],
             "detail": json.loads(r["detail"] or "{}")} for r in rows]


def trace_by_id(con, trace_id):
    """All steps of one draft request, in order (the observability page)."""
    rows = con.execute("SELECT * FROM trace_steps WHERE trace_id=? ORDER BY id", (trace_id,)).fetchall()
    return [{"trace_id": r["trace_id"], "draft_id": r["message_id"], "step": r["step"], "ms": r["ms"], "at": r["created_at"],
             "detail": json.loads(r["detail"] or "{}")} for r in rows]


def trace_ids(con, limit=200):
    """The ids of the latest draft requests, newest first."""
    return [r["trace_id"] for r in con.execute(
        "SELECT trace_id, MAX(id) AS last FROM trace_steps GROUP BY trace_id ORDER BY last DESC LIMIT ?", (limit,))]


def emails_brief(con, ids):
    """Date, sender and subject of a few emails, in the order of ids (for lists on the observability page; no email text)."""
    ids = [int(i) for i in ids if str(i).lstrip("-").isdigit()]
    if not ids:
        return []
    rows = con.execute(
        "SELECT e.id, e.sent_at, e.subject, (SELECT COALESCE(NULLIF(p.name, ''), p.address) FROM participants p "
        "WHERE p.email_id=e.id AND p.role='from' LIMIT 1) AS sender FROM emails e WHERE e.id IN (%s)" % ",".join("?" * len(ids)), ids).fetchall()
    by = {r["id"]: {"id": r["id"], "date": (r["sent_at"] or "")[:10], "sender": r["sender"] or "", "subject": r["subject"] or "(no subject)"} for r in rows}
    return [by[i] for i in ids if i in by]


def add_draft_edits(con, draft_id, edits):
    """Store the critic's proposed edits for a draft. edits: [{"find", "replace", "reason"}], in order."""
    con.executemany("INSERT INTO draft_edits (draft_id, position, old_text, new_text, reason) VALUES (?,?,?,?,?)",
                    [(draft_id, i, e["find"], e["replace"], e.get("reason")) for i, e in enumerate(edits)])
    con.commit()


def draft_edits(con, draft_id, status=None):
    """Edits proposed for a draft, in position order, optionally filtered by status."""
    sql, args = "SELECT * FROM draft_edits WHERE draft_id=?", [draft_id]
    if status:
        sql += " AND status=?"; args.append(status)
    return con.execute(sql + " ORDER BY position", args).fetchall()


def set_edit_status(con, edit_id, status):
    """Set an edit's status (pending, accepted, rejected)."""
    con.execute("UPDATE draft_edits SET status=? WHERE id=?", (status, edit_id))
    con.commit()


def set_email_html(con, source, message_id, html):
    """Store the HTML version of an email we already have (display only). Returns True if it was stored.
    html == "" is stored too: it means 'checked, this email has no HTML version' so it is not fetched again."""
    if html is None:
        return False
    r = con.execute("SELECT id FROM emails WHERE source=? AND message_id=?", (source, message_id)).fetchone()
    if not r:
        return False
    con.execute("INSERT OR REPLACE INTO email_html (email_id, html) VALUES (?,?)", (r["id"], html))
    con.commit()
    return True


def email_html(con, email_id):
    """The stored HTML body of an email, or None."""
    r = con.execute("SELECT html FROM email_html WHERE email_id=?", (email_id,)).fetchone()
    return (r["html"] or None) if r else None


def set_labels(con, labels):
    """Replace the list of Gmail labels. labels: [{'id', 'name', 'type'}]."""
    con.execute("DELETE FROM labels")
    con.executemany("INSERT OR REPLACE INTO labels (id, name, type) VALUES (?,?,?)",
                    [(l["id"], l["name"], l.get("type") or "user") for l in labels])
    con.commit()


def set_label_members(con, label_id, message_ids):
    """Make exactly these Gmail messages members of one label (the label as Gmail has it now). Unknown messages are ignored."""
    con.execute("DELETE FROM email_labels WHERE label_id=?", (label_id,))
    ids = list(message_ids)
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        con.execute("INSERT OR IGNORE INTO email_labels (email_id, label_id) SELECT id, ? FROM emails WHERE source='gmail' AND message_id IN (%s)" % ",".join("?" * len(part)),
                    [label_id] + part)
    con.commit()


def add_email_labels(con, source, message_id, label_ids):
    """Attach Gmail label ids to an email, ignoring duplicates."""
    r = con.execute("SELECT id FROM emails WHERE source=? AND message_id=?", (source, message_id)).fetchone()
    if r:
        con.executemany("INSERT OR IGNORE INTO email_labels (email_id, label_id) VALUES (?,?)", [(r["id"], l) for l in label_ids])
        con.commit()


def save_gmail_draft(con, message_id, gmail_draft_id):
    """Remember the Gmail draft id created for a message."""
    con.execute("INSERT OR REPLACE INTO draft_gmail (message_id, gmail_draft_id, created_at) VALUES (?,?,?)",
                (message_id, gmail_draft_id, _now()))
    con.commit()


def gmail_draft_for(con, message_id):
    """The Gmail draft id saved for a message, or None."""
    r = con.execute("SELECT gmail_draft_id FROM draft_gmail WHERE message_id=?", (message_id,)).fetchone()
    return r["gmail_draft_id"] if r else None
