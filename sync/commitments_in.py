"""Commitments: the model reads emails and keeps a list of promises and open items per contact.

Three jobs:
  check_contact   reads the contact's emails newer than the marker (all of them the first time), adds new commitments,
                  closes ones the emails settle, then moves the marker. Nothing new = no model call.
  check_draft     the critic reads your draft: adds new promises it makes, marks open ones it fulfils as pending.
  confirm_sent    the email you actually sent confirms the draft's commitments. If you edited it, one model call checks.

The model is passed in as a function call_model(system, user) -> text, so tests run without one.
Every model answer is checked before it touches the database; bad items are dropped and counted.
"""
import json, re
import db

SYSTEM_READ = """You keep a list of commitments between the user and one contact, from their emails.
A commitment is a promise or open item: something someone said they will do, or was asked to do and agreed to.
Not commitments: pleasantries, vague hopes, things already done in the same email, newsletters.
Only commitments between the user and THIS contact (named below). If a thread includes other people, ignore what they promise or are asked to do. Automated notices and calendar replies are only commitments if someone must still act.
direction follows who must act: the user's own actions are always "owed_by_me", even if the email only says the user will attend or do something.
Never put account, pension, card or ID numbers in the text.
Each email below is marked FROM YOU or FROM CONTACT. direction is "owed_by_me" when the user must act, "owed_to_me" when the contact must act, "unknown" if unclear.
You also get the commitments already open. Do not add one twice. If an email shows an open one is done, list it under resolved.
Answer with JSON only, no other text:
{"new": [{"text": "short plain sentence", "direction": "owed_by_me|owed_to_me|unknown", "email_id": <id of the email that makes it>}],
 "resolved": [{"commitment_id": <id>, "email_id": <id of the email that settles it>}]}
Empty lists are fine and common."""

SYSTEM_CRITIC = """You check an email draft written by the user to one contact.
Open commitments are listed. Say which new promises the draft makes, and which open commitments owed by the user the draft fulfils.
Answer with JSON only: {"new": ["short plain sentence", ...], "fulfilled": [<commitment_id>, ...]}
Empty lists are fine and common."""

SYSTEM_CONFIRM = """The user wrote a draft, then sent a different email. Listed are commitments the draft created or fulfilled.
Say which of them the SENT email still does. Answer with JSON only: {"kept": [<commitment_id>, ...]}"""

DIRECTIONS = {"owed_by_me", "owed_to_me", "unknown"}
MAX_BODY = 3000
BATCH = 15


class ModelError(Exception):
    """The model did not return usable JSON."""
    pass


def ask_json(call_model, system, user):
    """Calls the model; one retry if the answer is not a JSON object."""
    last = None
    for _ in range(2):
        text = call_model(system, user)
        m = re.search(r"\{.*\}", text or "", re.S)
        try:
            data = json.loads(m.group(0)) if m else None
        except ValueError:
            data = None
        if isinstance(data, dict):
            return data
        last = text
    raise ModelError(f"Model did not return JSON: {str(last)[:200]}")


def _open_list(con, contact_id):
    """All unresolved commitments for a contact."""
    rows = db.commitments_as_of(con, contact_id, "9999-12-31T00:00:00")
    return [r for r in rows if r["status"] != "resolved"]


def _fmt_open(rows):
    """Format open commitments as numbered lines for the prompt."""
    return "\n".join(f"[{r['id']}] ({r['direction']}, {r['status'] if 'status' in r.keys() else 'draft'}) {r['text']}" for r in rows) or "(none)"


def _batches(emails):
    """Groups of BATCH emails; emails with the same timestamp are never split (the marker is a timestamp)."""
    i = 0
    while i < len(emails):
        j = min(i + BATCH, len(emails))
        while j < len(emails) and emails[j]["sent_at"] == emails[j - 1]["sent_at"]:
            j += 1
        yield emails[i:j]
        i = j


def check_contact(con, contact_id, call_model, my_addresses):
    """Reads new emails for this contact. Returns counts. The marker moves only after a batch is stored."""
    mine = {a.lower() for a in my_addresses}
    address = db.addresses(con, contact_id)[0]
    emails = db.emails_to_check(con, address, db.commitments_marker(con, contact_id))
    names = {r[0] for r in con.execute("SELECT DISTINCT name FROM participants WHERE address=? AND name IS NOT NULL AND name<>''", (address,))}
    who_names = ", ".join(sorted(names))
    stats = {"emails_read": 0, "added": 0, "resolved": 0, "dropped": 0, "model_calls": 0}
    for batch in _batches(emails):
        ids = {e["id"] for e in batch}
        parts = []
        for e in batch:
            sender = con.execute("SELECT address FROM participants WHERE email_id=? AND role='from'", (e["id"],)).fetchone()
            who = "FROM YOU" if sender and sender["address"] in mine else "FROM CONTACT"
            parts.append(f"EMAIL {e['id']} | {who} | {e['sent_at']} | {e['subject']}\n{(e['body'] or '')[:MAX_BODY]}")
        open_now = _open_list(con, contact_id)
        user = (f"The contact: {address}" + (f" (also written as: {who_names})" if who_names else "") + "\n\n"
                + "Open commitments:\n" + _fmt_open(open_now) + "\n\nEmails, oldest first:\n\n" + "\n\n".join(parts))
        data = ask_json(call_model, SYSTEM_READ, user)
        stats["model_calls"] += 1
        open_ids = {r["id"] for r in open_now}
        for item in data.get("new") or []:
            ok = (isinstance(item, dict) and str(item.get("text", "")).strip() and item.get("email_id") in ids
                  and item.get("direction", "unknown") in DIRECTIONS)
            if not ok:
                stats["dropped"] += 1
                continue
            db.add_commitment(con, contact_id, item["text"].strip(), opened_email_id=item["email_id"],
                              direction=item.get("direction", "unknown"))
            stats["added"] += 1
        for item in data.get("resolved") or []:
            ok = isinstance(item, dict) and item.get("commitment_id") in open_ids and item.get("email_id") in ids
            if not ok:
                stats["dropped"] += 1
                continue
            db.resolve_commitment(con, item["commitment_id"], resolved_email_id=item["email_id"])
            stats["resolved"] += 1
        db.set_commitments_marker(con, contact_id, batch[-1]["sent_at"])
        stats["emails_read"] += len(batch)
    return stats


def _draft(con, draft_message_id):
    """Fetch a draft chat message by id, or raise if it is not a draft."""
    r = con.execute("SELECT * FROM chat_messages WHERE id=? AND is_draft=1", (draft_message_id,)).fetchone()
    if r is None:
        raise ValueError("Not a draft")
    return r


def check_draft(con, contact_id, draft_message_id, call_model):
    """The critic. New promises in the draft become commitments (source = the draft). Open ones it fulfils become pending."""
    d = _draft(con, draft_message_id)
    open_now = [r for r in _open_list(con, contact_id) if r["status"] == "open" and r["direction"] != "owed_to_me"]
    user = "Open commitments:\n" + _fmt_open(open_now) + "\n\nDraft:\n" + d["content"]
    data = ask_json(call_model, SYSTEM_CRITIC, user)
    stats = {"added": 0, "pending": 0, "dropped": 0}
    for text in data.get("new") or []:
        if isinstance(text, str) and text.strip():
            db.add_commitment(con, contact_id, text.strip(), direction="owed_by_me", opened_chat_message_id=draft_message_id)
            stats["added"] += 1
        else:
            stats["dropped"] += 1
    ids = {r["id"] for r in open_now}
    for cid in data.get("fulfilled") or []:
        if cid in ids:
            db.mark_pending(con, cid, d["created_at"])
            stats["pending"] += 1
        else:
            stats["dropped"] += 1
    return stats


def confirm_sent(con, contact_id, draft_message_id, sent_email_id, call_model):
    """The sent email confirms the draft's commitments. Unedited: no model call.
    Edited: one call decides which still hold; the rest are undone (new ones deleted, pending ones reopened)."""
    d = _draft(con, draft_message_id)
    sent = con.execute("SELECT body FROM emails WHERE id=?", (sent_email_id,)).fetchone()
    mine = con.execute("SELECT * FROM commitments WHERE contact_id=? AND opened_chat_message_id=?",
                       (contact_id, draft_message_id)).fetchall()
    pend = con.execute("SELECT * FROM commitments WHERE contact_id=? AND resolved_at IS NULL AND pending_at=?",
                       (contact_id, d["created_at"])).fetchall()
    items = list(mine) + [p for p in pend if p["id"] not in {m["id"] for m in mine}]
    stats = {"confirmed": 0, "undone": 0, "model_calls": 0}
    if not items:
        return stats
    if (sent["body"] or "").strip() == d["content"].strip():
        kept = {r["id"] for r in items}
    else:
        user = ("Commitments:\n" + _fmt_open(items) + "\n\nDRAFT:\n" + d["content"] + "\n\nSENT EMAIL:\n" + (sent["body"] or ""))
        kept = set(ask_json(call_model, SYSTEM_CONFIRM, user).get("kept") or [])
        stats["model_calls"] = 1
    for r in items:
        is_new = r["opened_chat_message_id"] == draft_message_id
        if r["id"] in kept:
            stats["confirmed"] += 1
            if is_new:       # the sent email is now the real source of the promise
                con.execute("UPDATE commitments SET opened_email_id=?, opened_chat_message_id=NULL, opened_at=(SELECT sent_at FROM emails WHERE id=?) WHERE id=?",
                            (sent_email_id, sent_email_id, r["id"]))
            else:
                db.resolve_commitment(con, r["id"], resolved_email_id=sent_email_id)
        else:
            stats["undone"] += 1
            if is_new:
                con.execute("DELETE FROM commitments WHERE id=?", (r["id"],))
            else:
                con.execute("UPDATE commitments SET pending_at=NULL WHERE id=?", (r["id"],))
    con.commit()
    return stats


def anthropic_model(model, max_tokens=2000):
    """call_model backed by the Anthropic API (pip install anthropic; ANTHROPIC_API_KEY must be set). Not used in tests."""
    import anthropic
    client = anthropic.Anthropic()
    def call(system, user):
        r = client.messages.create(model=model, max_tokens=max_tokens, system=system, messages=[{"role": "user", "content": user}])
        return r.content[0].text
    return call


def openai_model(model, max_tokens=2000):
    """call_model backed by the OpenAI API (pip install openai; OPENAI_API_KEY must be set). Not used in tests."""
    from openai import OpenAI
    client = OpenAI()
    def call(system, user):
        r = client.chat.completions.create(model=model, max_tokens=max_tokens,
                                           messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
        return r.choices[0].message.content
    return call
