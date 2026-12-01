"""Saving a draft into Gmail. This is the only place the assistant writes to your mailbox, and it can only create drafts.

There is no code anywhere in the project that sends an email: you open the draft in Gmail and press Send yourself.
(Google's smallest permission for creating drafts, gmail.compose, technically also allows sending. The assistant never uses that;
a test checks that the code contains no send call.)

It uses its own login token (token_compose.json), separate from the read-only sync token (token.json).
"""
import base64
from email.message import EmailMessage
from email.utils import parseaddr

SCOPE = "https://www.googleapis.com/auth/gmail.compose"


def compose_service(credentials_file="credentials.json", token_file="token_compose.json"):
    """Logs in once in the browser (permission: create drafts) and remembers it in token_compose.json."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    scopes = [SCOPE]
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


def reply_subject(subject):
    """Prefix a subject with 'Re: ' unless it already has a reply prefix."""
    s = (subject or "").strip()
    return s if s.lower().startswith(("re:", "sv:")) else "Re: " + s


def build_raw(to, subject, body):
    """Build a base64url-encoded RFC 822 message for the Gmail API."""
    m = EmailMessage()
    m["To"] = to
    m["Subject"] = subject
    m.set_content(body)
    return base64.urlsafe_b64encode(m.as_bytes()).decode()


def address_of(sender):
    """'Anna <anna@firm.com>' -> 'anna@firm.com'"""
    return parseaddr(sender or "")[1]


def create_draft(service, to, subject, body, thread_id=None):
    """Creates a Gmail draft (never sends). thread_id is the Gmail thread id, so the draft sits in the conversation.
    Returns the Gmail draft id."""
    message = {"raw": build_raw(to, subject, body)}
    if thread_id:
        message["threadId"] = thread_id
    made = service.users().drafts().create(userId="me", body={"message": message}).execute()
    return made["id"]
