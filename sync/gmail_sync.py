"""Gmail sync: copies new Gmail messages into the database and finishes provisional contacts when you have sent to them.

Two parts:
  1. sync(service, con, my_addresses)  talks to Gmail (needs your Google login), skips newsletters and automated mail,
     and stores each thread as soon as it is downloaded, oldest first. Waits and retries when Gmail says slow down.
  2. ingest(con, messages, my_addresses)  stores them. Works on any list of message dicts, so it is testable without Gmail.

"Only new" works without extra tables: the newest Gmail email already stored tells us where to start. We start one day
earlier, and an email already stored is skipped, so overlap is harmless.

Usage:
  python gmail_sync.py sync me@gmail.com[,other@alias.com] [--history [--max 300]]
      --history loads OLDER mail than you have (run again to go further back). --max N stops after N threads.   (needs credentials.json from Google Cloud, first run opens a login)
  python gmail_sync.py ingest messages.json me@gmail.com      (messages already downloaded, for testing)
"""
import base64, json, re, sys
from datetime import datetime, timedelta, timezone
import db, contacts_in

SKIP_LABELS = {"SPAM", "TRASH", "DRAFT"}
ADDR = re.compile(r"^\s*(?:\"?([^\"<]*?)\"?\s*)?<([^>]+)>\s*$")


def split_address(text):
    """'Name <a@b.com>' -> ('Name', 'a@b.com'); 'a@b.com' -> (None, 'a@b.com')."""
    m = ADDR.match(text or "")
    if m:
        return (m.group(1).strip() or None), m.group(2).strip().lower()
    return None, (text or "").strip().lower()


def real_addresses(items):
    """Addresses from a header list that contain '@', dropping placeholders."""
    out = []
    for t in items or []:
        name, a = split_address(t)
        if "@" in a:                      # drops 'undisclosed-recipients:;'
            out.append((name, a))
    return out


def iso_from_ms(ms):
    """ISO UTC timestamp from epoch milliseconds."""
    return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def normalize(m):
    """One Gmail message dict -> arguments for db.add_email, or None if it should be skipped.
    Expected keys (as Gmail returns them): id, threadId, internalDate (ms), sender, toRecipients, ccRecipients,
    bccRecipients, subject, plaintext_body (or plaintextBody), labelIds."""
    if SKIP_LABELS & set(m.get("labelIds") or []):
        return None
    sname, sender = split_address(m.get("sender"))
    to = real_addresses(m.get("toRecipients"))
    cc = real_addresses(m.get("ccRecipients")) + real_addresses(m.get("bccRecipients"))
    names = {a: n for n, a in to + cc if n}
    return dict(source="gmail", message_id=m["id"], sent_at=iso_from_ms(m["internalDate"]), sender=sender,
                to=[a for _, a in to], cc=[a for _, a in cc], subject=m.get("subject") or "",
                body=m.get("plaintext_body") or m.get("plaintextBody") or m.get("snippet") or "", thread_id="gmail:" + m["threadId"],
                sender_name=sname, names=names)


def ingest(con, messages, my_addresses, ask=input):
    """Stores messages; for every email you sent, finishes provisional contacts among the recipients.
    Returns counts."""
    mine = {a.strip().lower() for a in my_addresses}
    stats = {"new": 0, "already_had": 0, "skipped": 0, "sent_seen": 0, "contacts_finished": 0}
    for m in messages:
        kw = normalize(m)
        if kw is None:
            stats["skipped"] += 1
            continue
        had = con.execute("SELECT 1 FROM emails WHERE source='gmail' AND message_id=?", (kw["message_id"],)).fetchone()
        db.add_email(con, **kw)
        if m.get("labelIds"):
            db.add_email_labels(con, "gmail", kw["message_id"], m["labelIds"])           # which folders it is in
        if "html_body" in m:
            db.set_email_html(con, "gmail", kw["message_id"], m["html_body"] or "")      # display only
        stats["already_had" if had else "new"] += 1
        if kw["sender"] in mine or "SENT" in (m.get("labelIds") or []):
            stats["sent_seen"] += 1
            for addr in kw["to"] + kw["cc"]:
                cid = db.contact_id_for(con, addr)
                if cid is None:
                    continue
                if con.execute("SELECT status FROM contacts WHERE id=?", (cid,)).fetchone()["status"] == "provisional":
                    contacts_in.on_sent(con, cid, ask)
                    stats["contacts_finished"] += 1
    return stats


def query_for_new(con, first_days=30, now=None):
    """Gmail search text for 'everything new'. First time: the last N days. Later: since the newest stored email."""
    row = con.execute("SELECT MAX(sent_at) AS m FROM emails WHERE source='gmail'").fetchone()["m"]
    if row:
        start = datetime.fromisoformat(row) - timedelta(days=1)
    else:
        start = (now or datetime.now(timezone.utc).replace(tzinfo=None)) - timedelta(days=first_days)
    return "after:" + start.strftime("%Y/%m/%d")


def query_for_history(con):
    """Gmail search text for 'everything older than what is stored'. Used to load your whole mailbox in steps."""
    row = con.execute("SELECT MIN(sent_at) AS m FROM emails WHERE source='gmail'").fetchone()["m"]
    if not row:
        return ""
    return "before:" + (datetime.fromisoformat(row) + timedelta(days=1)).strftime("%Y/%m/%d")


# ---- Talking to Gmail (needs your Google login; not run in tests) ----

def _body(payload):
    """Plain text from a Gmail API message payload (falls back to the first part that has data)."""
    def walk(p):
        if p.get("mimeType") == "text/plain" and p.get("body", {}).get("data"):
            return base64.urlsafe_b64decode(p["body"]["data"]).decode("utf-8", "replace")
        for sub in p.get("parts", []) or []:
            r = walk(sub)
            if r:
                return r
        return None
    return walk(payload) or ""


def _html(payload):
    """The text/html part of a Gmail API message payload, or None. Used only to show the email as it looked."""
    def walk(p):
        if p.get("mimeType") == "text/html" and p.get("body", {}).get("data"):
            return base64.urlsafe_b64decode(p["body"]["data"]).decode("utf-8", "replace")
        for sub in p.get("parts", []) or []:
            r = walk(sub)
            if r:
                return r
        return None
    return walk(payload)


NOISE = "-category:promotions -category:social -category:updates -category:forums"   # automated mail is skipped


def _message_dict(m):
    """Flatten a Gmail API message into a dict of the fields the sync needs."""
    h = {x["name"].lower(): x["value"] for x in m["payload"]["headers"]}
    split = lambda k: [s.strip() for s in re.split(r",(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)", h.get(k, "")) if s.strip()]
    return dict(id=m["id"], threadId=m["threadId"], internalDate=m["internalDate"], sender=h.get("from"),
                toRecipients=split("to"), ccRecipients=split("cc"), bccRecipients=split("bcc"),
                subject=h.get("subject"), snippet=m.get("snippet"), plaintext_body=_body(m["payload"]), html_body=_html(m["payload"]),
                labelIds=m.get("labelIds", []))


def _with_retry(call, sleep, tries=6):
    """Gmail limits calls per minute. On that error wait and try again (30s, 60s, ...)."""
    for n in range(tries):
        try:
            return call()
        except Exception as e:
            status = getattr(getattr(e, "resp", None), "status", None)
            limited = status in (403, 429) and ("rateLimit" in str(e) or "Quota" in str(e) or status == 429)
            if not limited or n == tries - 1:
                raise
            sleep(30 * (n + 1))


def _list_position(con, tid, before):
    """Where this thread sits in Gmail's newest-first list for 'before:<date>': the date of its newest message that is
    older than the cut-off (NOT its first message: a thread started years ago would otherwise drag the loader past
    everything in between and leave a hole). None when no cut-off is given."""
    if not before:
        return None
    return con.execute("SELECT MAX(sent_at) AS m FROM emails WHERE thread_id=? AND sent_at < ?", ("gmail:" + tid, before)).fetchone()["m"]


def sync(service, con, my_addresses, first_days=30, ask=input, sleep=None, say=print, history=False, max_threads=None, before=None, skip_known=False, after=None):
    """Downloads threads with anything new and stores each one right away, oldest first.
    If it stops (limit, no network), run it again: it carries on from what is stored.
    history=True loads OLDER mail instead (everything before the oldest stored email), newest first, so a stop leaves
    one unbroken block and running it again carries on further back. max_threads limits one run (to try it small first)."""
    import time
    sleep = sleep or time.sleep
    if before is not None:                     # history from an explicit date: the stored oldest email is not a safe place to resume
        q = ("before:" + before.replace("-", "/") + (" after:" + after.replace("-", "/") if after else "") + " " + NOISE).strip()
    else:
        q = ((query_for_history(con) if history else query_for_new(con, first_days)) + " " + NOISE).strip()
    ids, token = [], None
    while True:
        r = _with_retry(lambda: service.users().threads().list(userId="me", q=q, pageToken=token, maxResults=100).execute(), sleep)
        ids += [t["id"] for t in r.get("threads", [])]
        token = r.get("nextPageToken")
        if not token or (history and max_threads and len(ids) >= max_threads):
            break
    total = {"new": 0, "already_had": 0, "skipped": 0, "sent_seen": 0, "contacts_finished": 0, "threads": 0, "oldest": None}
    if history and max_threads:
        ids = ids[:max_threads]
    say(f"{len(ids)} threads to read" + (" (older mail, newest first)" if history else ""))
    for n, tid in enumerate(ids if history else reversed(ids), 1):     # Gmail lists newest first; normal sync stores oldest first
        known = con.execute("SELECT MIN(sent_at) AS m FROM emails WHERE thread_id=?", ("gmail:" + tid,)).fetchone()["m"] if skip_known else None
        if known:                                          # a thread we already hold is not downloaded again
            total["threads"] += 1
            pos = _list_position(con, tid, before) or known
            total["oldest"] = pos if not total["oldest"] or pos < total["oldest"] else total["oldest"]
            continue
        th = _with_retry(lambda: service.users().threads().get(userId="me", id=tid, format="full").execute(), sleep)
        st = ingest(con, [_message_dict(m) for m in th.get("messages", [])], my_addresses, ask)
        for k, v in st.items():
            if k in total:
                total[k] += v
        total["threads"] += 1
        d0 = _list_position(con, tid, before) or con.execute("SELECT MIN(sent_at) AS m FROM emails WHERE thread_id=?", ("gmail:" + tid,)).fetchone()["m"]
        if d0 and (not total["oldest"] or d0 < total["oldest"]):
            total["oldest"] = d0
        if n % 20 == 0:
            say(f"  {n}/{len(ids)}")
    return total


SHOWN_SYSTEM = {"INBOX", "SENT", "DRAFT", "IMPORTANT", "STARRED", "SPAM", "TRASH"}


def sync_labels(service, con, sleep=None, say=print):
    """Copies your Gmail folders (labels) and which stored emails are in each. Read-only. Run every round, so moves
    between folders and archiving show up. Returns {'labels': n, 'memberships': n}."""
    import time
    sleep = sleep or time.sleep
    labels = _with_retry(lambda: service.users().labels().list(userId="me").execute(), sleep).get("labels", [])
    keep = [l for l in labels if l["id"] in SHOWN_SYSTEM or l.get("type") == "user"]
    db.set_labels(con, [{"id": l["id"], "name": l["name"], "type": l.get("type", "user")} for l in keep])
    total = 0
    wanted = set()
    for l in keep:
        if l["id"] in ("SPAM", "TRASH", "DRAFT"):
            continue                                   # those messages are not stored (on purpose), so there is nothing to tag
        ids, token = [], None
        while True:
            r = _with_retry(lambda: service.users().messages().list(userId="me", labelIds=[l["id"]], pageToken=token, maxResults=500).execute(), sleep)
            ids += [m["id"] for m in r.get("messages", [])]
            token = r.get("nextPageToken")
            if not token:
                break
        db.set_label_members(con, l["id"], ids)
        total += len(ids)
        if l["id"] == "INBOX" or l.get("type") == "user":
            wanted.update(ids)
    have = {r[0] for r in con.execute("SELECT message_id FROM emails WHERE source='gmail'")}
    missing = sorted(wanted - have)
    return {"labels": len(keep), "memberships": total, "missing": missing}


def fetch_missing(service, con, my_addresses, ids, limit=300, sleep=None):
    """Downloads mail that sits in your folders but was skipped by the normal sync (Promotions, Updates, ...), so every
    folder shows what Gmail shows. At most `limit` per call; returns how many are still missing."""
    import time
    sleep = sleep or time.sleep
    for mid in ids[:limit]:
        try:
            m = _with_retry(lambda: service.users().messages().get(userId="me", id=mid, format="full").execute(), sleep)
        except Exception:
            continue
        ingest(con, [_message_dict(m)], my_addresses, ask=lambda q: "n")
    return max(0, len(ids) - limit)


def backfill_html(service, con, sleep=None, say=print):
    """One-off: fetch the HTML version of emails you already stored (they were stored as plain text only).
    Safe to run again: threads whose emails all have HTML are skipped."""
    import time
    sleep = sleep or time.sleep
    threads = [r["thread_id"][len("gmail:"):] for r in con.execute(
        "SELECT DISTINCT e.thread_id FROM emails e LEFT JOIN email_html h ON h.email_id=e.id "
        "WHERE e.source='gmail' AND e.thread_id IS NOT NULL AND h.email_id IS NULL")]
    say(f"{len(threads)} threads to fetch")
    stored = 0
    for n, tid in enumerate(threads, 1):
        try:
            th = _with_retry(lambda: service.users().threads().get(userId="me", id=tid, format="full").execute(), sleep)
        except Exception as ex:
            say(f"  skipped a thread: {str(ex)[:120]}")
            continue
        for m in th.get("messages", []):
            h = _html(m["payload"])
            db.set_email_html(con, "gmail", m["id"], h or "")                 # "" = checked, no HTML version
            stored += bool(h)
        if n % 20 == 0:
            say(f"  {n}/{len(threads)}")
    return {"threads": len(threads), "emails_with_html": stored}


def google_service(credentials_file="credentials.json", token_file="token.json"):
    """Build an authenticated Gmail API client, running the OAuth flow if no token is saved."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    scopes = ["https://www.googleapis.com/auth/gmail.readonly"]     # read only
    creds = None
    try:
        creds = Credentials.from_authorized_user_file(token_file, scopes)
    except Exception:
        pass
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            creds = InstalledAppFlow.from_client_secrets_file(credentials_file, scopes).run_local_server(port=0)
        open(token_file, "w").write(creds.to_json())
    return build("gmail", "v1", credentials=creds)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    con = db.connect(db.default_path())
    if cmd == "sync" and len(sys.argv) >= 3:
        me = sys.argv[2].split(",")
        rest = sys.argv[3:]
        mx = int(rest[rest.index("--max") + 1]) if "--max" in rest else None
        print(sync(google_service(), con, me, history="--history" in rest, max_threads=mx))
    elif cmd == "backfill_html":
        print(backfill_html(google_service(), con))
    elif cmd == "ingest" and len(sys.argv) >= 4:
        print(ingest(con, json.load(open(sys.argv[2])), sys.argv[3].split(",")))
    else:
        print(__doc__)
