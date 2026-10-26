"""Drafting: the model writes a reply, a critic reviews it, every change is a saved version.

Flow (decided in the design document):
  new draft      drafter writes it (it may search the contact's emails up to 3 times), the reply is checked for
                 failures (one retry), then the critic fixes it quietly, at most 2 rounds.
  change request the drafter writes a new version from the chat; the critic proposes an edit list that waits for you.
  your own edit  saved as a new version; the critic proposes an edit list. Once you touch a draft it is yours:
                 the critic only proposes, nothing is applied without you.
  accept         applies the proposed edits you accept (all, or only some) as a new version.
Every request is capped at $0.10 (warning at $0.05). At the cap you get the best draft so far with a notice.
Failures show a visible message. Nothing here talks to Gmail: see review.py for the approval gate.

All models come in through Ctx.models (see models.py), so tests run with stand-ins.
"""
import html, json, re
import db, contacts_in, search as search_mod
from assemble import assemble, freeze, CostCap, CostMeter
from commitments_in import ask_json, ModelError

SYSTEM_CRITIC = """You review an email draft written for the user. The context (rules, history, commitments, the email being answered,
the user's request) comes first, then the draft.
Find only real problems: the draft breaks a rule, contradicts the context, invents a fact (a date, price, name or promise
that is not in the context), ignores an open commitment of this thread or the user's latest request, or has the wrong tone for the rules.
Do not rewrite for style or taste.
Answer with JSON only: {"edits": [{"find": "<text copied exactly from the draft>", "replace": "<new text>", "reason": "<short reason>"}]}
Each "find" must appear exactly once in the draft. If an edit makes another part inconsistent, include that edit too.
An empty list is the right answer when the draft is fine."""

REFUSALS = ("i can't help", "i cannot help", "i can’t help", "i'm sorry, but", "i am sorry, but", "as an ai",
            "i'm unable to", "i am unable to", "i cannot assist", "i can't assist", "i can’t assist")
DANGLING = {"and", "or", "the", "to", "of", "with", "for", "a", "an", "but", "that", "in", "on", "at"}


class DraftError(Exception):
    """Something failed in a way the user must see. str(e) is the visible message."""


class Ctx:
    def __init__(self, models, my_addresses, retrieve=None, use_search_tool=True, max_rounds=2, max_searches=3,
                 warn_at=0.05, cap=0.10, retriever_factory=None):
        self.models, self.my_addresses = models, [a.lower() for a in my_addresses]
        self.retrieve = retrieve                      # retrieve(query, before) -> [email ids], best first
        self.retriever_factory = retriever_factory    # retriever_factory(contact_address) -> retrieve (used when set)
        self.use_search_tool = use_search_tool
        self.max_rounds, self.max_searches = max_rounds, max_searches
        self.meter = CostMeter(lambda: models.spent, warn_at, cap)


# ---------------------------------------------------------------- small checks and text tools

def check_reply(text):
    """Returns None when the reply looks like an email, otherwise a short reason."""
    t = (text or "").strip()
    if not t:
        return "The model returned an empty reply."
    if len(t) < 15:
        return "The reply is too short to be an email."
    low = t.lower()
    if any(r in low[:150] for r in REFUSALS):
        return "The model refused or apologised instead of writing the email."
    last = re.findall(r"[A-Za-z']+", t[-40:])
    if t.endswith((",", ";", ":", "-", "(")) or (last and last[-1].lower() in DANGLING):
        return "The reply looks cut off."
    return None


RATIONALE_MARK = "---RATIONALE---"


def split_rationale(text):
    """The drafting call writes the email, then a line ---RATIONALE---, then a short rationale for you. Returns (email, rationale)."""
    t = text or ""
    i = t.find(RATIONALE_MARK)
    if i < 0:
        return t, ""
    return t[:i], t[i + len(RATIONALE_MARK):].strip()


EMAIL_MARK = "---EMAIL---"


def parse_answer(text):
    """The drafting call answers: CHECK list, ---EMAIL---, the email, ---RATIONALE---, the rationale. Returns (email, rationale, check).
    If the ---EMAIL--- marker is missing, the whole answer (up to ---RATIONALE---) is taken as the email."""
    t, check = text or "", ""
    if EMAIL_MARK in t:
        check, t = t.split(EMAIL_MARK, 1)
        check = check.replace("CHECK:", "", 1).strip()
    body, rationale = split_rationale(t)
    return body, rationale, check


def clean_body(text):
    t = (text or "").strip()
    t = re.sub(r"^```[a-zA-Z]*\n|\n```$", "", t).strip()
    t = re.sub(r"^(subject:.*\n+)", "", t, flags=re.I).strip()
    return t


def parse_edits(data, draft):
    """Keeps the edits whose text really appears once in the draft. Returns (edits, number dropped)."""
    out, dropped = [], 0
    for e in (data.get("edits") or []):
        if (isinstance(e, dict) and isinstance(e.get("find"), str) and isinstance(e.get("replace"), str)
                and e["find"] and e["find"] != e["replace"] and draft.count(e["find"]) == 1):
            out.append({"find": e["find"], "replace": e["replace"], "reason": str(e.get("reason", ""))[:200]})
        else:
            dropped += 1
    return out, dropped


def apply_edits(text, edits):
    """Applies edits one after another. An edit whose text is no longer there exactly once is skipped.
    Returns (new text, applied edits, skipped edits)."""
    applied, skipped = [], []
    for e in edits:
        if text.count(e["find"]) == 1:
            text = text.replace(e["find"], e["replace"], 1)
            applied.append(e)
        else:
            skipped.append(e)
    return text, applied, skipped


def _spans(draft, edits):
    spans = sorted(((draft.index(e["find"]), e) for e in edits if draft.count(e["find"]) == 1), key=lambda x: x[0])
    out, end = [], 0
    for pos, e in spans:
        if pos >= end:                               # overlapping edits are not shown twice
            out.append((pos, e)); end = pos + len(e["find"])
    return out


def markup_text(draft, edits):
    """Plain-text markup for the command line: [-removed-]{+added+}."""
    out, at = [], 0
    for pos, e in _spans(draft, edits):
        out += [draft[at:pos], f"[-{e['find']}-]{{+{e['replace']}+}}"]
        at = pos + len(e["find"])
    return "".join(out) + draft[at:]


def markup_html(draft, edits):
    """Same, for the web page: removals struck through, additions in bold."""
    out, at = [], 0
    for pos, e in _spans(draft, edits):
        out += [html.escape(draft[at:pos]), f"<del>{html.escape(e['find'])}</del><ins>{html.escape(e['replace'])}</ins>"]
        at = pos + len(e["find"])
    return "".join(out) + html.escape(draft[at:])


# ---------------------------------------------------------------- finding the thread to answer

def incoming_for_thread(con, thread_id, my_addresses, email_id=None):
    """The email being answered: the one you selected (email_id), or the newest one someone else sent. If the selected email is
    your own, the newest one from someone else before it. Returns (incoming dict, sender address, sender name) or None."""
    mine = {a.lower() for a in my_addresses}
    emails = db.thread(con, thread_id)
    if email_id is not None:
        ids = [e["id"] for e in emails]
        if int(email_id) in ids:
            emails = emails[:ids.index(int(email_id)) + 1]
    for e in reversed(emails):
        s = con.execute("SELECT address, name FROM participants WHERE email_id=? AND role='from'", (e["id"],)).fetchone()
        if s and s["address"] not in mine:
            who = f"{s['name']} <{s['address']}>" if s["name"] else s["address"]
            return ({"sent_at": e["sent_at"], "sender": who, "subject": e["subject"], "body": e["body"],
                     "thread_id": thread_id, "email_id": e["id"]}, s["address"], s["name"])
    return None


def make_retriever(con, address, models, rerank=False, time_weight=0.0, k=20, rerank_pool=None, split=False, rerank_role="rerank"):
    """Search used while drafting: keyword always, meaning too when an embedding model is available.
    rerank_pool: how many candidates the re-ranker reads (None = the top k). split: one small call turns the question into
    several short searches. rerank_role: which model role re-ranks and splits (a cheap one is fine).
    If the contact's whole history fits in the prompt, it is sent as is: no search and no model call."""
    def retrieve(query, before):
        vec = models.embed is not None
        call = models.fn(rerank_role) if (rerank or split) else None
        queries = search_mod.split_query(call, query) if split else None
        out = search_mod.search(con, address, query, keyword=True, vector=vec, use_rerank=rerank, time_weight=time_weight, k=k,
                                before=before, embed=models.embed, embed_model=models.embed_model, call_model=call,
                                rerank_pool=rerank_pool, queries=queries, skip_if_fits=True,
                                pool_k=max(50, rerank_pool or 0) if not split else 50)
        return [r["email_id"] for r in out["results"]]
    return retrieve


# ---------------------------------------------------------------- the model steps

def _write(con, ctx, assembled, address, before, notes):
    """The drafter step. Returns the draft text. May use the search tool. Raises DraftError after one failed retry."""
    models = ctx.models
    drafter = models.fn("drafter")

    def search_fn(q):
        ids = ctx.retrieve(q, before) if ctx.retrieve else []
        hits = []
        for i in ids[:5]:
            e = con.execute("SELECT id, sent_at, subject, body FROM emails WHERE id=?", (i,)).fetchone()
            hits.append({"email_id": e["id"], "sent_at": e["sent_at"], "subject": e["subject"], "snippet": " ".join((e["body"] or "")[:400].split())})
        return hits

    def once():
        if ctx.use_search_tool and ctx.retrieve:
            end = ("the finished email body." if assembled.get("version", "m2") == "m2"
                   else "the finished email, then the ---RATIONALE--- line and the rationale.")
            task = assembled["system"] + "\n\n" + assembled["user"] + "\n\nWhen you are done, the answer is " + end
            try:
                from search import answer_with_search
                r = answer_with_search(drafter, task, search_fn, max_searches=ctx.max_searches,
                                       budget_usd=ctx.meter.cap, cost_fn=lambda: models.spent)
                notes["searches"] = r["searches"]
                if r["stopped"] == "cost_cap":
                    notes["capped"] = True
                body, notes["rationale"], notes["check"] = parse_answer(r["answer"])
                return clean_body(body)
            except ModelError:
                pass                                   # the model did not follow the search format: plain drafting instead
        ctx.meter.check()
        body, notes["rationale"], notes["check"] = parse_answer(drafter(assembled["system"], assembled["user"]))
        return clean_body(body)

    text = once()
    problem = check_reply(text)
    if problem and not notes.get("capped"):
        ctx.meter.check()
        text = once()
        problem = check_reply(text)
    if problem:
        raise DraftError(f"No draft was saved. {problem} Try again, or write the reply yourself.")
    return text


def _critique(ctx, assembled, draft):
    """One critic call. Returns (valid edits, dropped count)."""
    user = assembled["user"] + "\n\n=== DRAFT TO REVIEW ===\n" + draft
    data = ask_json(ctx.meter.guard(ctx.models.fn("critic")), SYSTEM_CRITIC, user)
    return parse_edits(data, draft)


def _quiet_fix(ctx, assembled, text, notes):
    """Fresh drafts: apply the critic's edits without asking, at most max_rounds rounds."""
    for _ in range(ctx.max_rounds):
        try:
            edits, dropped = _critique(ctx, assembled, text)
        except CostCap:
            notes["capped"] = True
            break
        except ModelError:
            notes["critic_failed"] = True
            break
        notes["dropped_edits"] = notes.get("dropped_edits", 0) + dropped
        if not edits:
            break
        new, applied, _ = apply_edits(text, edits)
        if not applied or check_reply(new):
            break
        text = new
        notes["rounds"] = notes.get("rounds", 0) + 1
        notes["quiet_edits"] = notes.get("quiet_edits", 0) + len(applied)
    return text


def _propose(con, ctx, assembled, draft_id, text, notes):
    """Changed or user-written drafts: the critic proposes edits and they wait for the user. Off when the critic is off (max_rounds 0)."""
    if ctx.max_rounds <= 0:
        return []
    try:
        edits, dropped = _critique(ctx, assembled, text)
    except CostCap:
        notes["capped"] = True
        return []
    except ModelError:
        notes["critic_failed"] = True
        return []
    notes["dropped_edits"] = notes.get("dropped_edits", 0) + dropped
    if edits:
        db.add_draft_edits(con, draft_id, edits)
    return edits


# ---------------------------------------------------------------- the four things you can do

def _result(con, ctx, draft_id, version, text, notes, edits=()):
    pending = [dict(r) for r in db.draft_edits(con, draft_id, "pending")]
    return {"draft_id": draft_id, "version": version, "body": text, "pending_edits": pending,
            "notice": ctx.meter.notice() if notes.get("capped") else "", "warning": ctx.meter.warning(),
            "searches": notes.get("searches", []), "rounds": notes.get("rounds", 0), "quiet_edits": notes.get("quiet_edits", 0),
            "critic_failed": bool(notes.get("critic_failed")), "cost_usd": ctx.models.spent, "calls": ctx.models.calls,
            "markup": markup_text(text, [{"find": p["old_text"], "replace": p["new_text"]} for p in pending])}


def _extra(ctx, notes, incoming, before):
    return {"models": ctx.models.names, "searches": notes.get("searches", []), "incoming": incoming, "rounds": notes.get("rounds", 0),
            "quiet_edits": notes.get("quiet_edits", 0), "cost_usd": ctx.models.spent, "before": before,
            "rationale": notes.get("rationale") or None, "check": notes.get("check") or None}


def write_reply(con, ctx, thread_id, request="", new_session=False, email_id=None):
    """A draft for the newest email in the thread. First time: fresh draft, fixed quietly by the critic.
    With a request and earlier drafts in the chat: a changed version, edit list waits for you."""
    found = incoming_for_thread(con, thread_id, ctx.my_addresses, email_id)
    if not found:
        raise DraftError("There is no email from someone else in this thread to answer.")
    incoming, address, name = found
    cid = contacts_in.start_writing(con, address, name)
    session_id = db.start_session(con, cid, thread_id) if new_session else db.session_for_thread(con, cid, thread_id)
    return _draft_in_session(con, ctx, cid, address, incoming, session_id, request)


def _draft_in_session(con, ctx, cid, address, incoming, session_id, request):
    ctx.models.reset()
    if ctx.retriever_factory:
        ctx.retrieve = ctx.retriever_factory(address)
    notes = {}
    before = incoming["sent_at"]
    fresh = not db.list_drafts(con, session_id)
    try:
        ctx.meter.check()
        query = f"{incoming.get('subject', '')}\n{(incoming.get('body') or '')[:1500]}\n{request}"
        ids = ctx.retrieve(query, before) if ctx.retrieve else []
        assembled = assemble(con, cid, address, incoming, request=request, session_id=session_id, search_ids=ids,
                             before=before, my_addresses=ctx.my_addresses)
        text = _write(con, ctx, assembled, address, before, notes)
        if fresh:
            text = _quiet_fix(ctx, assembled, text, notes)
    except CostCap as ex:
        raise DraftError(str(ex) + " No draft was written.")
    if request.strip():
        db.add_chat(con, session_id, "user", request.strip())
    frozen = freeze(assembled, _extra(ctx, notes, incoming, before))
    draft_id, version = db.save_draft(con, session_id, "model", text, prompt_copy=frozen)
    if not fresh:
        _propose(con, ctx, assembled, draft_id, text, notes)
    ctx.models.attach_to_message(draft_id)
    return _result(con, ctx, draft_id, version, text, notes)


ASK_SYSTEM = """

The user is asking you a question about this thread, not asking for a draft. Answer in plain text, briefly and concretely,
using only the context above. If a current draft is shown, the question may be about it. Do not write a new draft unless asked."""


def _thread_setup(con, ctx, thread_id, email_id=None):
    found = incoming_for_thread(con, thread_id, ctx.my_addresses, email_id)
    if not found:
        raise DraftError("There is no email from someone else in this thread to answer.")
    incoming, address, name = found
    cid = contacts_in.start_writing(con, address, name)
    return incoming, address, cid, db.session_for_thread(con, cid, thread_id)


def write_own(con, ctx, thread_id, body, email_id=None):
    """You wrote the reply yourself. Saved as version 1 in your name; the critic proposes edits, nothing is applied."""
    body = (body or "").strip()
    if not body:
        raise DraftError("The reply is empty.")
    incoming, address, cid, session_id = _thread_setup(con, ctx, thread_id, email_id)
    if db.list_drafts(con, session_id):
        raise DraftError("This thread already has a draft. Edit that one instead.")
    ctx.models.reset()
    if ctx.retriever_factory:
        ctx.retrieve = ctx.retriever_factory(address)
    notes, before = {}, incoming["sent_at"]
    assembled = None
    try:
        ctx.meter.check()
        query = f"{incoming.get('subject', '')}\n{(incoming.get('body') or '')[:1500]}\n{body[:500]}"
        ids = ctx.retrieve(query, before) if ctx.retrieve else []
        assembled = assemble(con, cid, address, incoming, request="", session_id=session_id, search_ids=ids,
                             before=before, my_addresses=ctx.my_addresses)
    except CostCap:
        notes["capped"] = True
    if assembled is None:
        assembled = assemble(con, cid, address, incoming, request="", session_id=session_id, before=before, my_addresses=ctx.my_addresses)
        extra = {**_extra(ctx, notes, incoming, before), "edited_by": "you"}
        new_id, version = db.save_draft(con, session_id, "user", body, prompt_copy=freeze(assembled, extra))
    else:
        extra = {**_extra(ctx, notes, incoming, before), "edited_by": "you"}
        new_id, version = db.save_draft(con, session_id, "user", body, prompt_copy=freeze(assembled, extra))
        _propose(con, ctx, assembled, new_id, body, notes)
    ctx.models.attach_to_message(new_id)
    return _result(con, ctx, new_id, version, body, notes)


def ask(con, ctx, thread_id, question, current_text=None, email_id=None):
    """A question in the assistant chat ("did I answer everything?", "check the tone"). Answers in text, writes no draft."""
    question = (question or "").strip()
    if not question:
        raise DraftError("Type a question first.")
    incoming, address, cid, session_id = _thread_setup(con, ctx, thread_id, email_id)
    ctx.models.reset()
    if ctx.retriever_factory:
        ctx.retrieve = ctx.retriever_factory(address)
    before = incoming["sent_at"]
    drafts = db.list_drafts(con, session_id)
    current = (current_text or "").strip() or (drafts[-1]["content"] if drafts else "")      # what is in your reply box right now, saved or not
    try:
        ctx.meter.check()
        ids = ctx.retrieve(f"{incoming.get('subject', '')}\n{question}", before) if ctx.retrieve else []
        assembled = assemble(con, cid, address, incoming, request=question, session_id=session_id, search_ids=ids,
                             before=before, my_addresses=ctx.my_addresses)
        user = assembled["user"] + (("\n\n=== CURRENT DRAFT ===\n" + current) if current else "")
        text = ctx.meter.guard(ctx.models.fn("drafter"))(assembled["system"] + ASK_SYSTEM, user)
    except CostCap as ex:
        raise DraftError(str(ex) + " No answer was written.")
    except DraftError:
        raise
    except Exception as ex:
        raise DraftError(f"The model call failed, so there is no answer: {str(ex)[:200]}")
    text = (text or "").strip()
    if not text:
        raise DraftError("The model gave an empty answer. Try again.")
    db.add_chat(con, session_id, "user", question)
    aid = db.add_chat(con, session_id, "assistant", text)
    ctx.models.attach_to_message(aid)
    return {"answer": text, "cost_usd": ctx.models.spent, "calls": ctx.models.calls, "warning": ctx.meter.warning()}


def context_preview(con, ctx, thread_id):
    """What the assistant would be given for this thread right now (no model call, no search). For the context chips."""
    incoming, address, cid, session_id = _thread_setup(con, ctx, thread_id)
    a = assemble(con, cid, address, incoming, request="", session_id=session_id, before=incoming["sent_at"], my_addresses=ctx.my_addresses)
    return {"audit": a["audit"], "tokens": a["tokens"], "preview": True}


def _draft_info(con, draft_id):
    d = con.execute("SELECT m.*, s.contact_id, s.thread_id FROM chat_messages m JOIN chat_sessions s ON s.id=m.session_id "
                    "WHERE m.id=? AND m.is_draft=1", (draft_id,)).fetchone()
    if d is None:
        raise DraftError("That draft does not exist.")
    frozen = json.loads(d["prompt_copy"]) if d["prompt_copy"] else {}
    return d, frozen


def _adopt_text(con, session_id, text):
    """Text you typed in the reply box but never saved becomes the newest version (in your name, no critic call),
    so a change request starts from what you actually have, not from the last draft the assistant wrote."""
    text = (text or "").strip()
    drafts = db.list_drafts(con, session_id)
    if not text or not drafts or text == drafts[-1]["content"].strip():
        return
    d, frozen = _draft_info(con, drafts[-1]["id"])
    note = {**frozen, "edited_by": "you", "source_draft": frozen.get("source_draft", d["id"]), "cost_usd": 0.0, "rationale": None}
    db.save_draft(con, session_id, "user", text, prompt_copy=json.dumps(note, ensure_ascii=False))


def revise(con, ctx, draft_id, request, current_text=None, email_id=None):
    """You ask for a change ("shorter", "say no politely"). A new version; the critic's edit list waits for you."""
    if not (request or "").strip():
        raise DraftError("Say what you want changed.")
    d, frozen = _draft_info(con, draft_id)
    inc = frozen.get("incoming")
    if not inc:
        raise DraftError("This draft has no saved context, so it cannot be revised.")
    address = db.addresses(con, d["contact_id"])[0]
    if email_id is not None and d["thread_id"]:
        f = incoming_for_thread(con, d["thread_id"], ctx.my_addresses, email_id)
        if f:
            inc, address = f[0], f[1]
    _adopt_text(con, d["session_id"], current_text)
    return _draft_in_session(con, ctx, d["contact_id"], address, inc, d["session_id"], request)


def save_user_edit(con, ctx, draft_id, new_body):
    """You edited the text yourself. A new version in your name; the critic proposes edits, nothing is applied."""
    d, frozen = _draft_info(con, draft_id)
    new_body = (new_body or "").strip()
    if not new_body:
        raise DraftError("The draft is empty.")
    if new_body == d["content"].strip():
        raise DraftError("Nothing changed.")
    ctx.models.reset()
    notes = {}
    inc = frozen.get("incoming")
    address = db.addresses(con, d["contact_id"])[0]
    assembled = None
    if inc:
        assembled = assemble(con, d["contact_id"], address, inc, request="", session_id=d["session_id"], before=frozen.get("before"),
                             my_addresses=ctx.my_addresses)
    note = {**frozen, "edited_by": "you", "source_draft": frozen.get("source_draft", draft_id), "cost_usd": 0.0, "rationale": None}
    new_id, version = db.save_draft(con, d["session_id"], "user", new_body, prompt_copy=json.dumps(note, ensure_ascii=False))
    if assembled:
        _propose(con, ctx, assembled, new_id, new_body, notes)
    ctx.models.attach_to_message(new_id)
    return _result(con, ctx, new_id, version, new_body, notes)


def accept_edits(con, draft_id, only=None):
    """Apply pending edits as a new version. only: positions to accept (None = accept all). The rest are marked rejected."""
    d, frozen = _draft_info(con, draft_id)
    pending = db.draft_edits(con, draft_id, "pending")
    if not pending:
        raise DraftError("There are no proposed edits on this draft.")
    chosen = [p for p in pending if only is None or p["position"] in only]
    if not chosen:
        raise DraftError("None of those edit numbers exist.")
    edits = [{"find": p["old_text"], "replace": p["new_text"]} for p in chosen]
    text, applied, skipped = apply_edits(d["content"], edits)
    for p in pending:
        db.set_edit_status(con, p["id"], "accepted" if p["id"] in {c["id"] for c in chosen} else "rejected")
    if not applied:
        raise DraftError("The proposed edits no longer match the draft text.")
    note = {**frozen, "accepted_edits": len(applied), "source_draft": frozen.get("source_draft", draft_id), "rationale": None}
    new_id, version = db.save_draft(con, d["session_id"], "user", text, prompt_copy=json.dumps(note, ensure_ascii=False))
    return {"draft_id": new_id, "version": version, "body": text, "applied": len(applied), "skipped": len(skipped), "pending_edits": []}


# ---------------------------------------------------------------- what to answer, and what is on a thread

AUTOMATED = re.compile(r"(no[-_.]?reply|do[-_.]?not[-_.]?reply|receipts?@|notifications?@|mailer-daemon|newsletter|bounce|alerts?@|billing@|invoice|@(mail|email|e|em|news|updates?)\.)", re.I)


def inbox(con, my_addresses, days=14, now=None):
    """Threads whose newest email is from someone else, from the last `days` days, newest first.
    Each: thread_id, subject, sender, last_at, drafts (how many versions exist), approved (saved to Gmail)."""
    from datetime import datetime, timedelta
    mine = {a.lower() for a in my_addresses}
    cutoff = ((now or datetime.now()) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    out = []
    for t in con.execute("SELECT thread_id, MAX(sent_at) last FROM emails WHERE thread_id IS NOT NULL AND source='gmail' "
                         "GROUP BY thread_id HAVING last >= ? ORDER BY last DESC", (cutoff,)):
        e = con.execute("SELECT * FROM emails WHERE thread_id=? AND sent_at=? ORDER BY id DESC LIMIT 1", (t["thread_id"], t["last"])).fetchone()
        s = con.execute("SELECT address, name FROM participants WHERE email_id=? AND role='from'", (e["id"],)).fetchone()
        if not s or s["address"] in mine:
            continue
        n = con.execute("SELECT COUNT(*), COALESCE(MAX(m.approved),0) FROM chat_messages m JOIN chat_sessions x ON x.id=m.session_id "
                        "WHERE x.thread_id=? AND m.is_draft=1", (t["thread_id"],)).fetchone()
        out.append({"thread_id": t["thread_id"], "subject": e["subject"], "sender": f"{s['name']} <{s['address']}>" if s["name"] else s["address"],
                    "last_at": e["sent_at"], "drafts": n[0], "approved": bool(n[1]),
                    "preview": " ".join((e["body"] or "").split())[:120], "automated": bool(AUTOMATED.search(s["address"] or ""))})
    return out


def threads(con, my_addresses, days=14, now=None, label=None, limit=None, q=None):
    """Threads, newest first, like the folders of any mail client. Without `label` or `q`: every thread with an email in
    the last `days` days. With `label`: the newest `limit` threads in that Gmail folder ('DRAFTS' = threads with a saved draft).
    With `q`: threads whose subject or people match. Each: thread_id, subject, other (the person on the other side), last_at,
    preview, has_theirs, has_mine, drafts, approved (saved to Gmail), automated, labels."""
    from datetime import datetime, timedelta
    mine = {a.lower() for a in my_addresses}
    if label or q:
        cap = int(limit or 300)
        if q:
            like = "%" + q.lower() + "%"
            sql = ("SELECT thread_id FROM emails WHERE source='gmail' AND thread_id IS NOT NULL AND (lower(subject) LIKE ? OR id IN "
                   "(SELECT email_id FROM participants WHERE lower(address) LIKE ? OR lower(COALESCE(name,'')) LIKE ?)) GROUP BY thread_id ORDER BY MAX(sent_at) DESC LIMIT ?")
            args = (like, like, like, cap)
        elif label == "DRAFTS":
            sql = ("SELECT thread_id FROM (SELECT x.thread_id FROM chat_messages m JOIN chat_sessions x ON x.id=m.session_id WHERE m.is_draft=1 AND m.approved=1 "
                   "UNION SELECT e.thread_id FROM emails e JOIN email_labels l ON l.email_id=e.id WHERE l.label_id='DRAFT') WHERE thread_id IS NOT NULL LIMIT ?")
            args = (cap,)
        else:
            sql = ("SELECT e.thread_id FROM emails e JOIN email_labels l ON l.email_id=e.id WHERE e.source='gmail' AND e.thread_id IS NOT NULL AND l.label_id=? "
                   "GROUP BY e.thread_id ORDER BY MAX(e.sent_at) DESC LIMIT ?")
            args = (label, cap)
    else:
        cutoff = ((now or datetime.now()) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
        sql = "SELECT thread_id FROM emails WHERE source='gmail' AND thread_id IS NOT NULL GROUP BY thread_id HAVING MAX(sent_at) >= ?"
        args = (cutoff,)
    tids = [r[0] for r in con.execute(sql, args)]
    marks = ",".join("?" * len(tids)) or "NULL"
    by = {}
    for r in con.execute("SELECT e.id, e.thread_id, e.sent_at, e.subject, substr(e.body,1,400) body, p.address fa, p.name fn FROM emails e "
                         "LEFT JOIN participants p ON p.email_id=e.id AND p.role='from' WHERE e.source='gmail' AND e.thread_id IN (" + marks + ") "
                         "ORDER BY e.thread_id, e.sent_at, e.id", tids):
        by.setdefault(r["thread_id"], []).append(r)
    to = {}
    for r in con.execute("SELECT p.email_id, p.address, p.name FROM participants p JOIN emails e ON e.id=p.email_id WHERE p.role='to' AND e.source='gmail' "
                         "AND e.thread_id IN (" + marks + ") ORDER BY p.rowid", tids):
        to.setdefault(r["email_id"], r)
    lab = {}
    for r in con.execute("SELECT DISTINCT e.thread_id, l.label_id FROM email_labels l JOIN emails e ON e.id=l.email_id WHERE e.source='gmail' AND e.thread_id IN (" + marks + ")", tids):
        lab.setdefault(r["thread_id"], []).append(r["label_id"])
    dr = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT x.thread_id, COUNT(*), COALESCE(MAX(m.approved),0) FROM chat_messages m JOIN chat_sessions x ON x.id=m.session_id WHERE m.is_draft=1 GROUP BY x.thread_id")}
    out = []
    for tid, es in by.items():
        theirs = [e for e in es if (e["fa"] or "") not in mine]
        last = es[-1]
        if theirs:
            o = theirs[-1]; other_addr, other_name = o["fa"], o["fn"]
        else:
            t = to.get(last["id"]); other_addr, other_name = (t["address"], t["name"]) if t else ("", "")
        d = dr.get(tid, (0, 0))
        out.append({"thread_id": tid, "subject": last["subject"], "other": f"{other_name} <{other_addr}>" if other_name else other_addr,
                    "last_at": last["sent_at"], "preview": " ".join((last["body"] or "").split())[:120],
                    "count": len(es), "has_theirs": bool(theirs), "has_mine": len(theirs) < len(es), "drafts": d[0], "approved": bool(d[1]),
                    "automated": bool(AUTOMATED.search(other_addr or "")), "labels": lab.get(tid, [])})
    out.sort(key=lambda r: r["last_at"], reverse=True)
    return out


def _reply_to_email(con, draft_id):
    """Which email this draft answers (its id), from the frozen copy saved with it. None for old drafts without one."""
    try:
        d, frozen = _draft_info(con, draft_id)
        return (frozen.get("incoming") or {}).get("email_id")
    except Exception:
        return None


def thread_view(con, thread_id, my_addresses):
    """Everything the screen needs for one thread: the emails, and the draft versions with the pending edits of the newest."""
    mine = {a.lower() for a in my_addresses}
    emails = []
    for e in db.thread(con, thread_id):
        s = con.execute("SELECT address, name FROM participants WHERE email_id=? AND role='from'", (e["id"],)).fetchone()
        emails.append({"id": e["id"], "sent_at": e["sent_at"], "subject": e["subject"], "body": e["body"],
                       "from": (s["address"] if s else "?"), "name": ((s["name"] or "").strip() if s else ""), "mine": bool(s and s["address"] in mine),
                       "html": db.email_html(con, e["id"])})
    known = {}
    for e in emails:
        if e["name"]:
            known[e["from"]] = e["name"]
    for e in emails:
        e["name"] = e["name"] or known.get(e["from"], "")
    drafts = []
    for sess in con.execute("SELECT id FROM chat_sessions WHERE thread_id=? ORDER BY id", (thread_id,)):
        for dr in db.list_drafts(con, sess["id"]):
            drafts.append({"id": dr["id"], "session": sess["id"], "version": dr["version"], "by": "you" if dr["role"] == "user" else "model",
                           "content": dr["content"], "approved": bool(dr["approved"]), "created_at": dr["created_at"],
                           "gmail_draft_id": db.gmail_draft_for(con, dr["id"]), "to_email": _reply_to_email(con, dr["id"])})
    pending = []
    if drafts:
        last = drafts[-1]
        rows = db.draft_edits(con, last["id"], "pending")
        ed = [{"find": r["old_text"], "replace": r["new_text"]} for r in rows]
        pending = [{"position": r["position"], "find": r["old_text"], "replace": r["new_text"], "reason": r["reason"]} for r in rows]
        last["markup_html"] = markup_html(last["content"], ed)
        last["markup"] = markup_text(last["content"], ed)
    chat = []
    for sess in con.execute("SELECT id FROM chat_sessions WHERE thread_id=? ORDER BY id", (thread_id,)):
        for m in db.chat_messages(con, sess["id"]):
            if m["is_draft"]:
                v = next((x["version"] for x in drafts if x["id"] == m["id"]), None)
                chat.append({"id": m["id"], "role": "draft", "version": v, "by": "you" if m["role"] == "user" else "model", "created_at": m["created_at"]})
            else:
                chat.append({"id": m["id"], "role": m["role"], "content": m["content"], "created_at": m["created_at"]})
    return {"thread_id": thread_id, "emails": emails, "drafts": drafts, "pending_edits": pending, "chat": chat}


EXPLAIN_SYSTEM = """You explain edits that were made to an email reply the user is writing. You get the email being answered, the reply after the edits, and a numbered list of the edits (old text -> new text).
For each number give an importance and one short reason (at most 25 words). The reason first says what is weak about the old text (for example "Not warm enough."), then how the new text fixes it:
high   = changes the meaning, a commitment, a fact, or the main message
medium = clarity or tone
low    = wording or polish
Answer with JSON only: {"edits":[{"n":1,"importance":"high","why":"..."}]}"""


def explain_edits(con, ctx, draft_id, edits):
    """The assistant rates each edit in one draft (importance and a short reason). Writes nothing to the chat."""
    d, frozen = _draft_info(con, draft_id)
    edits = [e for e in (edits or []) if isinstance(e, dict)][:40]
    if not edits:
        raise DraftError("There are no edits to explain.")
    inc = frozen.get("incoming") or {}
    ctx.models.reset()
    lines = "\n".join(f"{e.get('n')}. {e.get('old', '') or '(nothing)'} -> {e.get('new', '') or '(removed)'}" for e in edits)
    user = f"EMAIL BEING ANSWERED:\n{(inc.get('body') or '')[:1500]}\n\nMY REPLY AFTER THE EDITS:\n{d['content']}\n\nEDITS:\n{lines}"
    try:
        ctx.meter.check()
        text = ctx.meter.guard(ctx.models.fn("drafter"))(EXPLAIN_SYSTEM, user)
    except CostCap as ex:
        raise DraftError(str(ex) + " No explanation was written.")
    except DraftError:
        raise
    except Exception as ex:
        raise DraftError(f"The model call failed, so there is no explanation: {str(ex)[:200]}")
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        items = json.loads(m.group(0))["edits"] if m else []
    except Exception:
        items = []
    out = []
    for it in items:
        try:
            imp = str(it.get("importance", "")).lower()
            out.append({"n": int(it["n"]), "importance": imp if imp in ("high", "medium", "low") else "medium", "why": str(it.get("why", ""))[:200]})
        except Exception:
            continue
    if not out:
        raise DraftError("The assistant did not return a usable explanation. Try again.")
    return {"edits": out, "cost_usd": ctx.models.spent}


CRITIQUE_SYSTEM = """You explain the rationale of an email reply the user is about to send, and say honestly where it is weak. You get the email being answered and the reply.
You also get the background the reply was written from. Say whether it works, what it misses (anything in their email left unanswered, a missing commitment or date, an unclear ask), whether it breaks a rule, contradicts the background or states something the background does not support, and whether the tone or length is off. Do not flatter. If it is fine, say so briefly.
Answer with JSON only: {"summary":"one or two short sentences, at most 40 words","detail":"3 to 6 short sentences with the specifics and what to change"}"""


def critique_draft(con, ctx, draft_id):
    """The rationale for one draft (summary + longer detail). Normally written by the drafting call itself; this makes a call only when none was stored."""
    d, frozen = _draft_info(con, draft_id)
    stored = (frozen.get("rationale") or "").strip()
    if stored:                                   # written by the drafting call itself: no second call
        first = re.split(r"(?<=[.!?])\s+", stored, maxsplit=1)[0]
        return {"summary": first[:400], "detail": stored[:1500], "cost_usd": 0.0}
    inc = frozen.get("incoming") or {}
    ctx.models.reset()
    background = (frozen.get("user") or "")[:60000]       # the rules, facts, commitments and history the draft was written from
    user = (f"BACKGROUND THE REPLY WAS WRITTEN FROM (rules, facts, commitments, earlier emails):\n{background}\n\n"
            if background else "") + f"EMAIL BEING ANSWERED:\n{(inc.get('body') or '')[:2000]}\n\nTHE REPLY:\n{d['content']}"
    try:
        ctx.meter.check()
        text = ctx.meter.guard(ctx.models.fn("drafter"))(CRITIQUE_SYSTEM, user)
    except CostCap as ex:
        raise DraftError(str(ex) + " No rationale was written.")
    except DraftError:
        raise
    except Exception as ex:
        raise DraftError(f"The model call failed, so there is no rationale: {str(ex)[:200]}")
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        j = json.loads(m.group(0)) if m else {}
    except Exception:
        j = {}
    summ = str(j.get("summary", "")).strip()[:400]
    if not summ:
        raise DraftError("The assistant did not return a usable rationale. Try again.")
    return {"summary": summ, "detail": str(j.get("detail", "")).strip()[:1500], "cost_usd": ctx.models.spent}


DISCUSS_SYSTEM = """You help the user refine ONE specific edit that was made to their email reply. You get the email being answered, the reply as it reads now, the edit (old text -> new text), the earlier messages about this edit, and the user's latest message.
If the user wants the edit changed (softer, shorter, not as far, different wording, or their own idea), put the exact words that should appear in the reply in place of this edit in "replacement" (it may be an empty string to drop the edit), and make "answer" ONE short sentence saying why you chose that wording.
If the user gives their own exact wording (for example \"use 'let's find a time'\"), put THEIR words in \"replacement\" unchanged, and make \"answer\" a short, honest comment on how it reads (one or two sentences, including any concern about tone, clarity or what it commits them to). Never apply or praise it automatically; the user decides.
If the user asks why, or asks you to explain, "replacement" is null and "answer" explains in at most 4 short sentences.
Never repeat the replacement inside "answer".
Answer with JSON only: {"answer":"...","replacement":null}"""


def discuss_edit(con, ctx, draft_id, edit, request, history=None):
    """A short back-and-forth about one edit. Writes nothing to the chat. May propose new wording for that edit only."""
    request = (request or "").strip()
    if not request:
        raise DraftError("Say what you think of this edit.")
    d, frozen = _draft_info(con, draft_id)
    edit = edit if isinstance(edit, dict) else {}
    inc = frozen.get("incoming") or {}
    ctx.models.reset()
    hist = "\n".join(f"{'USER' if h.get('role') == 'user' else 'ASSISTANT'}: {str(h.get('text', ''))[:400]}" for h in (history or [])[-6:] if isinstance(h, dict))
    user = (f"EMAIL BEING ANSWERED:\n{(inc.get('body') or '')[:1500]}\n\nREPLY AS IT READS NOW:\n{d['content']}\n\n"
            f"THE EDIT: {edit.get('old', '') or '(nothing)'} -> {edit.get('new', '') or '(removed)'}\n\nEARLIER MESSAGES ABOUT THIS EDIT:\n{hist or '(none)'}\n\nUSER NOW: {request}")
    try:
        ctx.meter.check()
        text = ctx.meter.guard(ctx.models.fn("drafter"))(DISCUSS_SYSTEM, user)
    except CostCap as ex:
        raise DraftError(str(ex) + " No answer was written.")
    except DraftError:
        raise
    except Exception as ex:
        raise DraftError(f"The model call failed, so there is no answer: {str(ex)[:200]}")
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        j = json.loads(m.group(0)) if m else {}
    except Exception:
        j = {}
    answer = str(j.get("answer") or (text or "")).strip()[:600]
    rep = j.get("replacement")
    return {"answer": answer, "replacement": (str(rep) if isinstance(rep, str) else None), "cost_usd": ctx.models.spent}
