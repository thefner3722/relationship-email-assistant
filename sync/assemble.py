"""Context assembly: everything the model sees when it writes a draft, collected, labelled, ordered and cut to fit.

assemble(...) is a pure function of the database (it only reads). Same database and same inputs give the same prompt.
It is rebuilt every time you return to a thread.

Precedence, highest first (decided in the design document):
  this chat and latest request, contact rules, past emails, commitments, uploads, past chats (other threads),
  other memory, global rules.
Cutting to fit: each source has its own budget. Nothing is cut because of its precedence.
Contact rules and global rules are never cut. The incoming email is shown in full up to a large cap.

Also here: CostMeter, the $0.05 warning and $0.10 hard cap for one draft request.
"""
import os
import json
import db
import search as search_mod

CHARS_PER_TOKEN = 4
DEFAULT_BUDGETS = {          # in tokens (a guess of 4 characters per token)
    "thread": 12000,         # earlier emails in this thread
    "past_emails": 12000,    # emails found by search
    "uploads": 8000,
    "past_chats": 4000,      # chats on other threads with this contact
    "commitments": 3000,
    "memory": 2000,
    "chat": 6000,            # earlier messages of this chat
}
EMAIL_CAP = 3000             # characters of one email body shown in thread or search results
INCOMING_CAP = 12000

PRECEDENCE = ["this chat and the latest request", "contact rules", "past emails", "commitments", "uploads",
              "past chats (other threads)", "other memory", "global rules"]

SYSTEM = """You write email replies for the user, in the user's voice, to the incoming email below.
Answer in three parts, in this order, with these exact markers:
CHECK: list every date, price, name, fact and promise your reply will state or commit to, each with where in the context it comes
from (quote a few words). If nothing in the context says it outright (your own inference or a guess does not count), write NONE next to it and leave it out of the email. A promise to do something new, such as check, ask, send or call, needs a source that says the user will do it.
---EMAIL---
the email body: no subject line and no notes inside it.
---RATIONALE---
one to three short sentences that explain why you wrote it this way: what you answered, which facts, rules or commitments from the
context you relied on, and anything you were unsure of or left out. If a point is a guess, say so.

The context has labelled sections. When sections disagree, follow the one that comes first in this order:
""" + "\n".join(f"{i}. {p}" for i, p in enumerate(PRECEDENCE, 1)) + """

Rules for the facts: use only what is in the context. Do not invent dates, prices, promises or names.
Open commitments in this thread must be addressed in the reply (done, or a clear next step).
Commitments from other threads and past emails are background; use them only if relevant.
If you lack a fact, say so plainly in the draft rather than guessing.
Make no commitment the context does not support (a promise to do something new, such as check, ask, send or call, needs a source in the context that says the user will do it), address every open commitment in this thread, and follow the contact rules and the tone."""


# The prompt of M2 (the email only, no rationale in the call). The default again: the M3 test showed the judge score fell and this puts it back.
SYSTEM_M2 = """You write email replies for the user, in the user's voice, to the incoming email below.
Write only the email body: no subject line, no notes to the user, no commentary.

The context has labelled sections. When sections disagree, follow the one that comes first in this order:
""" + "\n".join(f"{i}. {p}" for i, p in enumerate(PRECEDENCE, 1)) + """

Rules for the facts: use only what is in the context. Do not invent dates, prices, promises or names.
Open commitments in this thread must be addressed in the reply (done, or a clear next step).
Commitments from other threads and past emails are background; use them only if relevant.
If you lack a fact, say so plainly in the draft rather than guessing."""


def prompt_version():
    """Which prompt the drafting call gets: "m2" (email only; the default), "check" (CHECK list, email, rationale) or "nocheck" (email, rationale).
    Set with ASSISTANT_PROMPT. ASSISTANT_NO_CHECK=1 is the older way to ask for "nocheck"."""
    v = os.environ.get("ASSISTANT_PROMPT", "")
    if v in ("m2", "check", "nocheck"):
        return v
    return "nocheck" if os.environ.get("ASSISTANT_NO_CHECK") == "1" else "m2"


# Variant without the CHECK list (an extra comparison in M3, ASSISTANT_NO_CHECK=1): the email first, then ---RATIONALE--- and the rationale.
SYSTEM_NOCHECK = SYSTEM.replace(
    """Answer in three parts, in this order, with these exact markers:
CHECK: list every date, price, name, fact and promise your reply will state or commit to, each with where in the context it comes
from (quote a few words). If nothing in the context says it outright (your own inference or a guess does not count), write NONE next to it and leave it out of the email. A promise to do something new, such as check, ask, send or call, needs a source that says the user will do it.
---EMAIL---
the email body: no subject line and no notes inside it.
""",
    "Answer in two parts. First the email body: no subject line and no notes inside it. Then a line with exactly\n")


def est_tokens(text):
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def _fit(items, budget_chars, newest_first=False):
    """items: strings in display order. Keeps whole items while they fit. If the very first kept candidate is too big
    it is cut to the budget with a [cut] mark. Returns (kept strings in display order, number dropped)."""
    order = list(reversed(items)) if newest_first else list(items)
    kept, used = [], 0
    for it in order:
        if used + len(it) <= budget_chars:
            kept.append(it); used += len(it)
        elif not kept:
            kept.append(it[:budget_chars] + "\n[cut]"); used = budget_chars
            break
        else:
            break
    if newest_first:
        kept.reverse()
    return kept, len(items) - len(kept)


def _snip(text, n=240):
    t = " ".join((text or "").split())
    return t[:n] + ("…" if len(t) > n else "")


def _mark(items, kept_n, newest_first=False):
    """Items (display order) with a flag saying whether each one went into the prompt. _fit keeps a block at one end."""
    n = len(items)
    inn = set(range(n - kept_n, n)) if newest_first else set(range(kept_n))
    return [{**it, "in": i in inn} for i, it in enumerate(items)][:80]


def _email_item(con, e, my_addresses=()):
    s = _sender(con, e["id"])
    mine = any(a.lower() in s.lower() for a in my_addresses)
    who = "You" if mine else (s.split("<")[0].strip() or s)
    return {"title": e["subject"] or "(no subject)", "meta": f"{who} · {e['sent_at'][:16].replace('T', ' ')}",
            "text": _snip(e["body"]), "email": e["id"], "thread": e["thread_id"]}


def _sender(con, email_id):
    r = con.execute("SELECT address, name FROM participants WHERE email_id=? AND role='from'", (email_id,)).fetchone()
    if not r:
        return "?"
    return f"{r['name']} <{r['address']}>" if r["name"] else r["address"]


def _fmt_email(con, e, my_addresses=()):
    body = (e["body"] or "").strip()
    cut = len(body) > EMAIL_CAP
    s = _sender(con, e["id"])
    mine = any(a.lower() in s.lower() for a in my_addresses)
    return (f"From {'YOU' if mine else s} | {e['sent_at'][:16]} | {e['subject']}\n"
            f"{body[:EMAIL_CAP]}{' [cut]' if cut else ''}")


def assemble(con, contact_id, address, incoming, *, request="", session_id=None, search_ids=None,
             before=None, budgets=None, my_addresses=()):
    """Builds the prompt for one draft request.

    incoming   dict: sent_at, sender, subject, body, optional thread_id. The email being answered.
    request    your latest request in the chat ("make it shorter", "say no politely"). Empty on a first draft.
    session_id the chat session on this thread (its earlier messages are included)
    search_ids email ids found by search, best first (empty or None: no search results section)
    before     the no-peeking cutoff (default: the incoming email's date)
    Returns {"system", "user", "audit", "request", "before"}. `audit` says what each source contributed."""
    before = before or incoming["sent_at"]
    bud = {**DEFAULT_BUDGETS, **(budgets or {})}
    thread_id = incoming.get("thread_id")
    sections, audit = [], []

    def add(key, title, body, available=None, included=None, cut=0, never_cut=False, rank=None, items=None):
        audit.append({"source": key, "title": title, "available": available, "included": included, "dropped": cut,
                      "chars": len(body), "tokens": est_tokens(body), "never_cut": never_cut, "precedence": rank,
                      "items": items or []})
        if body.strip():
            sections.append((key, f"=== {title} ===\n{body.strip()}"))

    # (the order of the sections in the prompt is set at the end, for the prompt cache; precedence is in SYSTEM)
    g = db.global_rules(con, before)
    add("global_rules", "GLOBAL RULES (lowest priority, apply to every contact)", g, 1 if g else 0, 1 if g else 0, never_cut=True, rank=8,
        items=[{"title": "Rules for every contact", "meta": "always followed", "text": _snip(g, 600), "in": True}] if g else [])

    frows = list(db.memory_facts(con, contact_id, before))
    facts = [f["fact"] for f in frows]
    kept, dropped = _fit([f"- {x}" for x in facts], bud["memory"] * CHARS_PER_TOKEN, newest_first=True)
    add("memory", "OTHER MEMORY ABOUT THIS CONTACT", "\n".join(kept), len(facts), len(kept), dropped, rank=7,
        items=_mark([{"title": _snip(f["fact"], 160), "meta": f"as of {str(f['as_of'])[:10]}", "text": ""} for f in frows], len(kept), True))

    chats = [m for m in db.past_chats(con, contact_id, before) if m["session_id"] != session_id and not m["is_draft"]]
    kept, dropped = _fit([f"[{m['created_at'][:10]}] {m['role'].upper()}: {m['content']}" for m in chats],
                         bud["past_chats"] * CHARS_PER_TOKEN, newest_first=True)
    add("past_chats", "EARLIER CHATS ABOUT THIS CONTACT (other threads)", "\n".join(kept), len(chats), len(kept), dropped, rank=6,
        items=_mark([{"title": _snip(m["content"], 110), "meta": f"{m['created_at'][:10]} · {m['role']} · other thread", "text": ""} for m in chats], len(kept), True))

    ups = db.uploads(con, contact_id, before)
    kept, dropped = _fit([f"FILE {u['filename']} (added {u['created_at'][:10]})\n{u['text']}" for u in ups],
                         bud["uploads"] * CHARS_PER_TOKEN, newest_first=True)
    add("uploads", "UPLOADED FILES FOR THIS CONTACT", "\n\n".join(kept), len(ups), len(kept), dropped, rank=5,
        items=_mark([{"title": u["filename"], "meta": f"added {u['created_at'][:10]}", "text": _snip(u["text"])} for u in ups], len(kept), True))

    # commitments: this thread first, then other threads, then ones with no thread
    this_t, other_t, no_t = [], [], []
    meta_of = {}
    for c in db.commitments_as_of(con, contact_id, before):
        if c["status"] == "resolved":
            continue
        who = {"owed_by_me": "you owe", "owed_to_me": "they owe you", "unknown": "unclear who"}[c["direction"]]
        line = f"- ({who}{', done in a draft, not yet sent' if c['status'] == 'pending' else ''}) {c['text']}"
        tid = None
        cit = {"title": _snip(c["text"], 160), "meta": who + (" · done in a draft" if c["status"] == "pending" else ""), "text": ""}
        if c["opened_email_id"]:
            cit["email"] = c["opened_email_id"]
        meta_of[line] = cit
        if c["opened_email_id"]:
            r = con.execute("SELECT thread_id FROM emails WHERE id=?", (c["opened_email_id"],)).fetchone()
            tid = r["thread_id"] if r else None
            cit["thread"] = tid
            cit["meta"] += " · this thread" if (thread_id and tid == thread_id) else " · other thread"
            (this_t if thread_id and tid == thread_id else other_t).append(line)
        else:
            no_t.append(line)
    lines = ([("THIS THREAD", this_t)] if this_t else []) + ([("OTHER THREAD (act only if relevant)", other_t)] if other_t else []) \
        + ([("NO THREAD (from a chat, an upload or older notes)", no_t)] if no_t else [])
    flat, heads = [], {}
    for head, ls in lines:
        for l in ls:
            heads[len(flat)] = head
            flat.append(l)
    kept, dropped = _fit(flat, bud["commitments"] * CHARS_PER_TOKEN)
    out, last = [], None
    for i, l in enumerate(kept):
        if heads[i] != last:
            out.append(f"{heads[i]}:"); last = heads[i]
        out.append(l)
    add("commitments", "OPEN COMMITMENTS WITH THIS CONTACT", "\n".join(out), len(flat), len(kept), dropped, rank=4,
        items=_mark([meta_of[l] for l in flat], len(kept)))

    found = []
    thread_ids = {e["id"] for e in (db.thread(con, thread_id, before) if thread_id else [])}
    pool = {e["id"]: e for e in db.contact_pool(con, address, before)}     # search results must belong to this contact
    for i in search_ids or []:
        e = pool.get(i)
        if e is not None and e["id"] not in thread_ids and not (thread_id and e["thread_id"] == thread_id):   # the thread is already in the prompt
            found.append(e)
    kept, dropped = _fit([_fmt_email(con, e, my_addresses) for e in found], bud["past_emails"] * CHARS_PER_TOKEN)
    add("past_emails", "PAST EMAILS FOUND BY SEARCH (best first)", "\n\n".join(kept), len(found), len(kept), dropped, rank=3,
        items=_mark([_email_item(con, e, my_addresses) for e in found], len(kept)))

    cr = db.contact_rules(con, contact_id, before)
    add("contact_rules", "CONTACT RULES (always followed)", cr, 1 if cr else 0, 1 if cr else 0, never_cut=True, rank=2,
        items=[{"title": "Rules for this contact", "meta": "always followed", "text": _snip(cr, 600), "in": True}] if cr else [])

    earlier = list(db.thread(con, thread_id, before)) if thread_id else []
    kept, dropped = _fit([_fmt_email(con, e, my_addresses) for e in earlier], bud["thread"] * CHARS_PER_TOKEN, newest_first=True)
    add("thread", "EARLIER EMAILS IN THIS THREAD (oldest first)", "\n\n".join(kept), len(earlier), len(kept), dropped, rank=None,
        items=_mark([_email_item(con, e, my_addresses) for e in earlier], len(kept), True))

    inc_body = (incoming.get("body") or "").strip()
    inc = (f"From {incoming.get('sender', '?')} | {incoming['sent_at'][:16]} | {incoming.get('subject', '')}\n"
           f"{inc_body[:INCOMING_CAP]}{' [cut]' if len(inc_body) > INCOMING_CAP else ''}")
    add("incoming", "THE EMAIL YOU ARE REPLYING TO", inc, 1, 1, never_cut=True, rank=None,
        items=[{"title": incoming.get("subject") or "(no subject)", "meta": f"{(incoming.get('sender') or '?').split('<')[0].strip() or incoming.get('sender')} · {incoming['sent_at'][:16].replace('T', ' ')}",
                "text": _snip(inc_body), "in": True, **({"email": incoming["email_id"], "thread": thread_id} if incoming.get("email_id") else {})}])

    chat = db.chat_messages(con, session_id) if session_id else []
    kept, dropped = _fit([f"{'YOU' if m['role'] == 'user' else 'DRAFT' if m['is_draft'] else 'ASSISTANT'}: {m['content']}" for m in chat],
                         bud["chat"] * CHARS_PER_TOKEN, newest_first=True)
    add("chat", "THIS CHAT SO FAR", "\n\n".join(kept), len(chat), len(kept), dropped, rank=1,
        items=_mark([{"title": _snip(m["content"], 110), "meta": ("you" if m["role"] == "user" else "draft" if m["is_draft"] else "assistant"), "text": ""} for m in chat], len(kept), True))

    req = request.strip() or "Write the reply."
    add("request", "YOUR LATEST REQUEST (highest priority)", req, 1, 1, never_cut=True, rank=1)

    # Order for the provider's prompt cache: everything that stays the same between a first draft and its revisions
    # comes first; what changes with your request (search results, the chat, the request) comes last.
    v = prompt_version()
    order = ["global_rules", "memory", "past_chats", "uploads", "commitments", "contact_rules", "thread", "incoming",
             "past_emails", "chat", "request"]
    if v == "m2":      # the order of M2: the search results come before the contact rules and the email you answer
        order = ["global_rules", "memory", "past_chats", "uploads", "commitments", "past_emails", "contact_rules", "thread", "incoming",
                 "chat", "request"]
    sections.sort(key=lambda kv: order.index(kv[0]))
    user = "\n\n".join(text for _, text in sections)
    system = {"m2": SYSTEM_M2, "check": SYSTEM, "nocheck": SYSTEM_NOCHECK}[v]
    return {"system": system, "user": user, "audit": audit, "request": req, "before": before, "version": v,
            "tokens": est_tokens(system) + est_tokens(user)}


def freeze(result, extra=None):
    """The frozen copy saved with a draft: the exact system and user text plus the audit."""
    return json.dumps({"system": result["system"], "user": result["user"], "audit": result["audit"],
                       "before": result["before"], "tokens": result["tokens"], **(extra or {})}, ensure_ascii=False)


def render_audit(frozen, full=False):
    """Plain-text view of a frozen copy: headline totals, then what each source contributed (and optionally the whole prompt)."""
    d = json.loads(frozen) if isinstance(frozen, str) else frozen
    out = [f"Context audit. Cutoff (no emails after): {d['before']}   About {d['tokens']} tokens sent"]
    if d.get("models"):
        out.append("Models: " + ", ".join(f"{k}={v}" for k, v in d["models"].items()))
    if d.get("searches"):
        out.append("Searches by the model: " + "; ".join(d["searches"]))
    out.append("")
    out.append(f"{'Source':46} {'in prompt':>9} {'available':>9} {'dropped':>7} {'tokens':>7}")
    for a in d["audit"]:
        flag = "  (never cut)" if a["never_cut"] else ""
        out.append(f"{a['title'][:46]:46} {a['included'] if a['included'] is not None else '':>9} "
                   f"{a['available'] if a['available'] is not None else '':>9} {a['dropped']:>7} {a['tokens']:>7}{flag}")
    if full:
        out += ["", "----- SYSTEM -----", d["system"], "", "----- USER -----", d["user"]]
    return "\n".join(out)


# ---------------------------------------------------------------- cost cap

class CostCap(Exception):
    """Raised before a model call when the draft request has reached its cost cap."""


class CostMeter:
    """Money spent on one draft request. warn_at and cap come from the design document ($0.05 and $0.10).
    cost_fn() returns the dollars spent so far on this request (the model wrapper keeps that count)."""
    NOTICE = "Stopped at the ${cap:.2f} cost limit for one draft. This is the best draft so far."
    WARNING = "This draft has cost more than ${warn:.2f} so far."

    def __init__(self, cost_fn, warn_at=0.05, cap=0.10):
        self.cost_fn, self.warn_at, self.cap = cost_fn, warn_at, cap

    @property
    def spent(self):
        return self.cost_fn()

    @property
    def warned(self):
        return self.spent >= self.warn_at

    def check(self):
        if self.spent >= self.cap:
            raise CostCap(self.NOTICE.format(cap=self.cap))

    def notice(self):
        return self.NOTICE.format(cap=self.cap)

    def warning(self):
        return self.WARNING.format(warn=self.warn_at) if self.warned else ""

    def guard(self, call_model):
        """Wraps call_model(system, user): refuses to start a call once the cap is reached."""
        def guarded(system, user):
            self.check()
            return call_model(system, user)
        return guarded
