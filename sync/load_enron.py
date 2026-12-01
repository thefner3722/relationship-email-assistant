"""Load the M2 messages.jsonl (Enron, Kaminski mailbox) into the database.

Usage: python load_enron.py path/to/messages.jsonl [db_path]
messages.jsonl has no thread_id, so one is derived: same subject (Re:/Fwd: removed), at least one shared address,
and no more than 30 days since the thread's last email. Otherwise it starts a new thread.
A message listed under several contacts appears several times in the file; it is stored once.
"""
import json, re, sys
from datetime import datetime, timedelta, timezone
import db

PREFIX = re.compile(r"^\s*((re|fw|fwd)\s*:\s*)+", re.I)


def thread_key(subject):
    """Normalised subject used to group Enron emails into threads."""
    s = PREFIX.sub("", subject or "").strip().lower()
    s = re.sub(r"\s+", " ", s)
    return s or None


def to_iso(date_str):
    """Same format for every email so date comparison works: UTC, YYYY-MM-DDTHH:MM:SS."""
    d = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
    if d.tzinfo is not None:
        d = d.astimezone(timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%S")


WINDOW = timedelta(days=30)


def assign_threads(msgs):
    """msgs: list of (message_id, sent_iso, subject, addresses). Returns {message_id: thread_id or None}."""
    open_threads = {}    # subject key -> list of [thread_id, last_date, address set]
    out, counter = {}, {}
    for mid, sent, subject, addrs in sorted(msgs, key=lambda x: (x[1], x[0])):
        key = thread_key(subject)
        if key is None:
            out[mid] = None
            continue
        when = datetime.fromisoformat(sent)
        for t in open_threads.setdefault(key, []):
            if when - t[1] <= WINDOW and t[2] & addrs:
                t[1], t[2] = when, t[2] | addrs
                out[mid] = t[0]
                break
        else:
            counter[key] = counter.get(key, 0) + 1
            tid = f"enron:{key}:{counter[key]}"
            open_threads[key].append([tid, when, set(addrs)])
            out[mid] = tid
    return out


def load(con, path):
    """Load Enron messages from a JSONL file into the database; returns (loaded, skipped)."""
    rows, skipped = {}, 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            m = json.loads(line)
            try:
                sent = to_iso(m["date"])
            except (KeyError, ValueError):
                skipped += 1          # no usable date: cannot enforce the no-peeking rule
                continue
            rows.setdefault(m["message_id"], (m, sent))      # same message under several contacts: keep one
    threads = assign_threads([
        (mid, sent, m.get("subject"),
         {a.lower() for a in [m["from"], *(m.get("to") or []), *(m.get("cc") or [])] if a})
        for mid, (m, sent) in rows.items()])
    for mid, (m, sent) in rows.items():
        db.add_email(con, "enron", mid, sent, m["from"], to=m.get("to") or [], cc=m.get("cc") or [],
                     subject=m.get("subject") or "", body=m.get("body") or "",
                     thread_id=threads[mid], sender_name=m.get("from_name"))
    return len(rows), skipped


if __name__ == "__main__":
    con = db.connect(sys.argv[2] if len(sys.argv) > 2 else db.default_path())
    seen, skipped = load(con, sys.argv[1])
    n = con.execute("SELECT COUNT(*) FROM emails WHERE source='enron'").fetchone()[0]
    print(f"lines read {seen}, skipped (no date) {skipped}, emails stored {n}")
