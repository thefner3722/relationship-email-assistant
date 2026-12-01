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
    """Settings for one drafting session: models, the user's addresses, search and critic options and the cost meter."""
    def __init__(self, models, my_addresses, retrieve=None, use_search_tool=True, max_rounds=2, max_searches=3,
                 warn_at=0.05, cap=0.10, retriever_factory=None):
        self.models, self.my_addresses = models, [a.lower() for a in my_addresses]
        self.retrieve = retrieve                      # retrieve(query, before) -> [email ids], best first
        self.retriever_factory = retriever_factory    # retriever_factory(contact_address) -> retrieve (used when set)
        self.use_search_tool = use_search_tool
        self.max_rounds, self.max_searches = max_rounds, max_searches
        self.side_spent = 0.0                         # dollars spent on the commitments update before a draft: not counted against the draft's own limit
        self.meter = CostMeter(lambda: max(0.0, models.spent - self.side_spent), warn_at, cap)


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

# Edit notes (M4). When the user asks for a change to an existing draft, the same call that writes the new version also lists what it
# changed, with an importance and a short reason for each change. The page shows these next to the edits, so no second "rate and explain"
# call is needed. Only change requests get this instruction. A fresh draft does not: on fresh drafts, asking the drafting call for extra
# output (the rationale) lowered the judge score from 4.20 to 3.96 on the 25 test cases. Change requests are not covered by those tests,
# so the effect of this instruction on the quality of a changed draft is not measured.
EDITS_MARK = "---EDITS---"
EDIT_NOTES_LINES = """

You are changing an earlier draft. At the very end of your answer, after everything else, add a line with exactly
---EDITS---
and then JSON only: {"edits":[{"old":"<the text you replaced, copied from the earlier draft>","new":"<the new text>","importance":"high","why":"<one short reason>"}]}
One entry per change you made. importance is high (changes the meaning, a commitment, a fact, or the main message), medium (clarity or tone) or low (wording or polish).
why is at most 25 words: first what is weak about the old text, then how the new text fixes it. This list is for the user only and is not part of the email."""


def split_edit_notes(text):
    """Cuts the ---EDITS--- block off the end of a drafting answer. Returns (the answer without it, list of {old, new, importance, why})."""
    t = text or ""
    i = t.find(EDITS_MARK)
    if i < 0:
        return t, []
    out = []
    m = re.search(r"\{.*\}", t[i + len(EDITS_MARK):], re.S)
    try:
        items = json.loads(m.group(0)).get("edits", []) if m else []
    except Exception:
        items = []                                   # a broken list never blocks the draft: the page falls back to "Rate and explain"
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        imp = str(it.get("importance", "")).lower()
        out.append({"old": str(it.get("old", ""))[:600], "new": str(it.get("new", ""))[:600],
                    "importance": imp if imp in ("high", "medium", "low") else "medium", "why": str(it.get("why", ""))[:200]})
    return t[:i].rstrip(), out[:40]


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
    """Strip code fences and a leading Subject line from model output."""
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
    """Non-overlapping (position, edit) pairs for edits whose find text occurs exactly once in the draft."""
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


def make_retriever(con, address, models, rerank=False, time_weight=0.0, k=20, rerank_pool=None, split=False, rerank_role="rerank",
                   keep_top=3):
    """Search used while drafting: keyword always, meaning too when an embedding model is available.
    rerank_pool: how many candidates the re-ranker reads (None = the top k). split: one small call turns the question into
    several short searches. rerank_role: which model role re-ranks and splits (a cheap one is fine).
    If the contact's whole history fits in the prompt, it is sent as is: no search and no model call.
    keep_top: the best 3 keyword hits and the best 3 meaning hits always stay in the result (search.keep_best; M4, item 1h)."""
    def retrieve(query, before):
        vec = models.embed is not None
        call = models.fn(rerank_role) if (rerank or split) else None
        queries = search_mod.split_query(call, query) if split else None
        out = search_mod.search(con, address, query, keyword=True, vector=vec, use_rerank=rerank, time_weight=time_weight, k=k,
                                before=before, embed=models.embed, embed_model=models.embed_model, call_model=call,
                                rerank_pool=rerank_pool, queries=queries, skip_if_fits=True, keep_top=keep_top if vec else 0,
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
        want = bool(notes.get("want_edit_notes"))        # a change request: the call also lists its changes (see EDIT_NOTES_LINES)
        more = EDIT_NOTES_LINES if want else ""
        if ctx.use_search_tool and ctx.retrieve:
            end = ("the finished email body." if assembled.get("version", "m2") in ("m2", "m2rule", "m2ask", "m2steps", "m2v4", "m2v5", "m2v6", "m2v7", "m2v8", "m2v9", "m2v10", "m2v11", "m2v12", "m2v13", "m2v14", "m2v15", "m2v16", "m2v17", "m2v18")
                   else "the finished email, then the ---RATIONALE--- line and the rationale.")
            if want:
                end += " At its very end, the ---EDITS--- line and the JSON list of your changes."
            task = assembled["system"] + "\n\n" + assembled["user"] + more + "\n\nWhen you are done, the answer is " + end
            try:
                from search import answer_with_search
                r = answer_with_search(drafter, task, search_fn, max_searches=ctx.max_searches,
                                       budget_usd=ctx.meter.cap, cost_fn=lambda: models.spent)
                notes["searches"] = r["searches"]
                if r["stopped"] == "cost_cap":
                    notes["capped"] = True
                answer, notes["edit_notes"] = split_edit_notes(r["answer"])
                body, notes["rationale"], notes["check"] = parse_answer(answer)
                return clean_body(body)
            except ModelError:
                pass                                   # the model did not follow the search format: plain drafting instead
        ctx.meter.check()
        answer, notes["edit_notes"] = split_edit_notes(drafter(assembled["system"], assembled["user"] + more))
        body, notes["rationale"], notes["check"] = parse_answer(answer)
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
    """Build the dict returned to the caller for a draft version, including pending edits and cost notices."""
    pending = [dict(r) for r in db.draft_edits(con, draft_id, "pending")]
    return {"draft_id": draft_id, "version": version, "body": text, "pending_edits": pending,
            "notice": ctx.meter.notice() if notes.get("capped") else "", "warning": ctx.meter.warning(),
            "searches": notes.get("searches", []), "rounds": notes.get("rounds", 0), "quiet_edits": notes.get("quiet_edits", 0),
            "critic_failed": bool(notes.get("critic_failed")), "cost_usd": ctx.models.spent, "calls": ctx.models.calls,
            "commitments_update": notes.get("commitments_update"),
            "markup": markup_text(text, [{"find": p["old_text"], "replace": p["new_text"]} for p in pending])}


def _extra(ctx, notes, incoming, before):
    """Build the extra fields stored with a draft: models, searches, rounds, cost and the incoming email."""
    return {"models": ctx.models.names, "searches": notes.get("searches", []), "incoming": incoming, "rounds": notes.get("rounds", 0),
            "quiet_edits": notes.get("quiet_edits", 0), "cost_usd": ctx.models.spent, "before": before,
            "rationale": notes.get("rationale") or None, "check": notes.get("check") or None, "edit_notes": notes.get("edit_notes") or None}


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


class Trace:
    """The step trace of one draft request (M4, asked for by the TA: "log the actions that happen").
    Each step is one row in trace_steps: its name, the milliseconds since the request started, and a few facts as JSON. All steps of a
    request share one trace id and are linked to the draft they produced, so a reviewer can follow one draft from the user's input,
    through retrieval and the model calls, to the output:  python sync/show_trace.py <draft id>.
    It records counts, ids, models, tokens and cost. It does not record email text; the full prompt is already kept with the draft."""
    def __init__(self, con):
        import time, uuid
        self.con, self.id, self._time, self.t0 = con, uuid.uuid4().hex[:12], time, time.time()

    def step(self, name, **detail):
        """Record one named step with its elapsed time and detail."""
        try:
            db.add_trace_step(self.con, self.id, name, int((self._time.time() - self.t0) * 1000), detail)
        except Exception:
            pass                                   # logging must never break a draft

    def link(self, message_id):
        """Attach this trace to the message it produced."""
        try:
            db.link_trace(self.con, self.id, message_id)
        except Exception:
            pass


def _auto_commitments(con, ctx, cid, address, notes):
    """Before a draft is written: bring this contact's commitments up to date from the emails, if the user switched that on.
    It runs only when there are emails with the contact that the reader has not seen yet, so most drafts cost nothing extra. Reading on
    every Gmail sync was rejected as too expensive (it would also read newsletters and receipts); here only contacts the user actually
    answers are read. A failure never blocks the draft: the draft is then written with the commitments as they were.
    The update has its own cost limit (the warning level of one draft, $0.05) and its cost does not count against the draft's limit.
    Before this, a contact with a long unread history used the whole $0.10 on reading and no draft was written (found Nov 22 on the
    demo mailbox). When the limit is reached the reading stops, what was read is kept, and the next draft continues from there."""
    if not getattr(ctx, "auto_commitments", False):
        return
    start = ctx.models.spent
    try:
        if not db.emails_to_check(con, address, db.commitments_marker(con, cid)):
            return
        import commitments_in
        budget, call = ctx.meter.warn_at, ctx.models.fn("commitments")

        def limited(system, user):
            if ctx.models.spent - start >= budget:
                raise CostCap("limit")
            return call(system, user)
        notes["commitments_update"] = commitments_in.check_contact(con, cid, limited, ctx.my_addresses)
    except CostCap:
        notes["commitments_update"] = {"stopped_early": f"Stopped at its own cost limit of ${ctx.meter.warn_at:.2f}. The emails read so far are kept "
                                                         "and the next draft for this contact continues from there. The draft is written as usual."}
    except Exception as ex:
        notes["commitments_update"] = {"error": str(ex)[:200]}
    finally:
        ctx.side_spent = ctx.models.spent - start


def _draft_in_session(con, ctx, cid, address, incoming, session_id, request):
    """Run the full drafting pipeline for one request inside an existing chat session."""
    ctx.models.reset()
    ctx.side_spent = 0.0
    if ctx.retriever_factory:
        ctx.retrieve = ctx.retriever_factory(address)
    notes = {}
    before = incoming["sent_at"]
    fresh = not db.list_drafts(con, session_id)
    tr = Trace(con)
    ctx.models.trace = tr
    thinking = getattr(ctx.models, "thinking", None) or {}
    tr.step("request", kind="new draft" if fresh else ("change request" if (request or "").strip() else "another draft"), contact=address, thread=incoming.get("thread_id"),
            answering_email=incoming.get("email_id"), user_request=(request or "")[:300], thinking=thinking.get("effort"))
    try:
        _auto_commitments(con, ctx, cid, address, notes)
        if notes.get("commitments_update") is not None:
            tr.step("commitments_update", **notes["commitments_update"])
        try:
            ctx.meter.check()
            query = f"{incoming.get('subject', '')}\n{(incoming.get('body') or '')[:1500]}\n{request}"
            ids = ctx.retrieve(query, before) if ctx.retrieve else []
            tr.step("retrieval", ran=bool(ctx.retrieve), query_chars=len(query), emails_found=len(ids), email_ids=list(ids)[:20])
            assembled = assemble(con, cid, address, incoming, request=request, session_id=session_id, search_ids=ids,
                                 before=before, my_addresses=ctx.my_addresses, latest_rules=getattr(ctx, "latest_rules", False))
            tr.step("context", prompt_version=assembled.get("version", "m2"), tokens=assembled.get("tokens"),
                    sections={a["source"]: f"{a['included']} of {a['available']}" for a in assembled.get("audit", []) if a.get("available")})
            if not fresh and (request or "").strip():      # edit notes only when a change was asked for; a new draft on an empty box is a fresh draft
                notes["want_edit_notes"] = True
            text = _write(con, ctx, assembled, address, before, notes)
            if notes.get("searches"):
                tr.step("search_tool", searches=len(notes["searches"]), queries=[str(q)[:120] for q in notes["searches"]][:5])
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
    except Exception as ex:
        tr.step("error", message=str(ex)[:300])
        raise
    finally:
        ctx.models.trace = None
    ctx.models.attach_to_message(draft_id)
    tr.step("output", draft_id=draft_id, version=version, chars=len(text), calls=ctx.models.calls, cost_usd=round(ctx.models.spent, 5),
            edit_notes=len(notes.get("edit_notes") or []), quiet_edits=notes.get("quiet_edits", 0))
    tr.link(draft_id)
    return _result(con, ctx, draft_id, version, text, notes)


ASK_SYSTEM = """

The user is asking you a question about this thread, not asking for a draft. Answer in plain text, briefly and concretely,
using only the context above. If a current draft is shown, the question may be about it. Do not write a new draft unless asked."""


def _thread_setup(con, ctx, thread_id, email_id=None):
    """Find the incoming email, contact and chat session for a thread, creating the session if needed."""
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
                             before=before, my_addresses=ctx.my_addresses, latest_rules=getattr(ctx, "latest_rules", False))
    except CostCap:
        notes["capped"] = True
    if assembled is None:
        assembled = assemble(con, cid, address, incoming, request="", session_id=session_id, before=before, my_addresses=ctx.my_addresses, latest_rules=getattr(ctx, "latest_rules", False))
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
                             before=before, my_addresses=ctx.my_addresses, latest_rules=getattr(ctx, "latest_rules", False))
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
    a = assemble(con, cid, address, incoming, request="", session_id=session_id, before=incoming["sent_at"], my_addresses=ctx.my_addresses, latest_rules=getattr(ctx, "latest_rules", False))
    return {"audit": a["audit"], "tokens": a["tokens"], "preview": True}


def _draft_info(con, draft_id):
    """The draft message row and its frozen context, or raise DraftError."""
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
                             my_addresses=ctx.my_addresses, latest_rules=getattr(ctx, "latest_rules", False))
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
    elif days >= 3650:
        # "All" in the page (its value is 3650 days). M4 fix for the empty list on the Enron demo database, found by the TA in the
        # M3 review: "All" used to mean "the last ten years", and the demo emails are from 1999 to 2002, so nothing was listed until
        # you searched (search has no date limit). "All" now has no date limit.
        sql = "SELECT thread_id FROM emails WHERE source='gmail' AND thread_id IS NOT NULL GROUP BY thread_id"
        args = ()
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


def _edit_notes(dr):
    """The list of changes the drafting call wrote for this draft (importance and reason for each), or [] when it wrote none."""
    try:
        return (json.loads(dr["prompt_copy"]) if dr["prompt_copy"] else {}).get("edit_notes") or []
    except Exception:
        return []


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
                           "gmail_draft_id": db.gmail_draft_for(con, dr["id"]), "to_email": _reply_to_email(con, dr["id"]),
                           "edit_notes": _edit_notes(dr)})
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


# ---------------------------------------------------------------- objectives and instructions for one contact (M4)
# The user edits these in the Context pop-over. They are stored as the contact rules (one dated text, old versions kept), with the two
# parts under two headings, so the prompt, the priority order and the test cases are unchanged: the prompt gets the same rules text as
# before. Rules written earlier without headings are shown as instructions.
OBJ_HEAD, INS_HEAD = "OBJECTIVES:", "INSTRUCTIONS:"


def split_rules(text):
    """Contact rules text -> (objectives, instructions)."""
    t = (text or "").strip()
    i, j = t.find(OBJ_HEAD), t.find(INS_HEAD)
    if i < 0 and j < 0:
        return "", t
    obj = t[i + len(OBJ_HEAD):(j if j > i else len(t))].strip() if i >= 0 else ""
    ins = t[j + len(INS_HEAD):(i if i > j else len(t))].strip() if j >= 0 else ""
    first = min(x for x in (i, j) if x >= 0)
    if t[:first].strip():                                # text above the first heading is kept, as instructions
        ins = (t[:first].strip() + "\n" + ins).strip()
    return obj, ins


def join_rules(objectives, instructions):
    """Combine objectives and instructions into one rules text with their headings."""
    obj, ins = (objectives or "").strip(), (instructions or "").strip()
    return "\n\n".join(x for x in ((OBJ_HEAD + "\n" + obj) if obj else "", (INS_HEAD + "\n" + ins) if ins else "") if x)


def _contact_of_thread(con, my_addresses, thread_id):
    """The contact id, address and name of the other party in a thread."""
    found = incoming_for_thread(con, thread_id, my_addresses)
    if not found:
        raise DraftError("There is no email from someone else in this thread, so there is no contact to set this for.")
    _, address, name = found
    return contacts_in.start_writing(con, address, name), address, name


def rules_get(con, my_addresses, thread_id):
    """Objectives and instructions set for the contact of a thread."""
    cid, address, name = _contact_of_thread(con, my_addresses, thread_id)
    obj, ins = split_rules(db.contact_rules(con, cid))
    return {"address": address, "name": name or "", "objectives": obj, "instructions": ins}


def rules_set(con, my_addresses, thread_id, objectives, instructions):
    """Saves a new dated version. Used from the next draft on; drafts already written keep the rules they were written with."""
    cid, _, _ = _contact_of_thread(con, my_addresses, thread_id)
    db.set_contact_rules(con, cid, join_rules(str(objectives or "")[:4000], str(instructions or "")[:4000]))
    return rules_get(con, my_addresses, thread_id)


# A suggestion never replaces what the user wrote. The model sees the current text and returns only lines to ADD; the page appends them
# to the box, and nothing is saved until the user clicks Save. One part at a time (objectives or instructions), each with its own button.
SUGGEST_PART = {
    "objectives": "objectives = what the user is trying to achieve with this contact. At most 3 short lines. Only what the emails show; if they show no aim, add nothing.",
    "instructions": "instructions = how to write to this contact: language, tone, length, greeting and sign-off, taken from how the user actually writes to them. At most 5 short lines.",
}
SUGGEST_RULES_SYSTEM = """You help the user set up how an email assistant should write to ONE contact. You get recent emails between the user (ME) and the contact (THEM), oldest first, and what the user has already written.
Propose lines to ADD for this part:
{part}
Each line starts with a dash. Do not repeat or reword anything the user already wrote; if nothing is missing, return an empty string.
Do not invent facts, plans or promises. Write in English unless all the emails are in another language.
Answer with JSON only: {{"add":"- ...\n- ..."}}"""


def _ask_add(ctx, system, user, what):
    """One model call that returns the "add" text of a JSON answer. Saves nothing."""
    ctx.models.reset()
    try:
        ctx.meter.check()
        text = ctx.meter.guard(ctx.models.fn("drafter"))(system, user)
    except CostCap as ex:
        raise DraftError(str(ex) + f" No {what} was written.")
    except DraftError:
        raise
    except Exception as ex:
        raise DraftError(f"The model call failed, so there is no {what}: {str(ex)[:200]}")
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        j = json.loads(m.group(0)) if m else None
    except Exception:
        j = None
    if not isinstance(j, dict) or "add" not in j:
        raise DraftError(f"The assistant did not return a usable {what}. Try again.")
    return str(j.get("add") or "").strip()[:2500]


def rules_suggest(con, ctx, thread_id, part="instructions", current="", limit=25):
    """Proposes lines to add to the contact's objectives or instructions, from the latest emails with this contact. Saves nothing."""
    if part not in SUGGEST_PART:
        raise DraftError("Ask for objectives or for instructions.")
    cid, address, _ = _contact_of_thread(con, ctx.my_addresses, thread_id)
    mine = {a.lower() for a in ctx.my_addresses}
    lines = []
    for e in list(db.contact_pool(con, address))[-limit:]:
        s = con.execute("SELECT address FROM participants WHERE email_id=? AND role='from'", (e["id"],)).fetchone()
        who = "ME" if s and s["address"] in mine else "THEM"
        lines.append(f"{e['sent_at'][:10]} {who}: {e['subject'] or ''}\n{' '.join((e['body'] or '')[:700].split())}")
    if not lines:
        raise DraftError("There are no emails with this contact to base a suggestion on.")
    user = f"ALREADY WRITTEN BY THE USER ({part}):\n{(current or '').strip()[:3000] or '(nothing yet)'}\n\nEMAILS:\n\n" + "\n\n".join(lines)
    add = _ask_add(ctx, SUGGEST_RULES_SYSTEM.format(part=SUGGEST_PART[part]), user, "suggestion")
    return {"part": part, "add": add, "cost_usd": ctx.models.spent}


# ---------------------------------------------------------------- commitments: read from the emails, and editable by the user (M4)
# Commitments come from two places. "Update from emails" runs the reader that existed since M3 (commitments_in.check_contact) for this
# contact: it reads the emails that are new since its last run, adds the commitments they make and closes the ones they settle. Before M4
# that reader only ran from the command line, so in the app the list stayed empty. The user can also type commitments in or delete them:
# saving closes a line that was removed (dated today, not erased) and adds a new line with today's date.
FAR = "9999-12-31T00:00:00"
SIDES = {"to_them": "owed_by_me", "to_you": "owed_to_me"}


def commitments_get(con, my_addresses, thread_id):
    """Open commitments for the contact of a thread, as dated lines in both directions."""
    cid, address, name = _contact_of_thread(con, my_addresses, thread_id)
    every = db.commitments_as_of(con, cid, FAR)
    rows = [c for c in every if c["status"] != "resolved"]
    # Each line starts with the date of the email (or chat message, upload or edit) that made the commitment, so it can be tracked.
    side = lambda d: [f"{(c['opened_at'] or '')[:10]}  {c['text']}" for c in rows if c["direction"] == d]
    # The log of commitments that are no longer open, newest first. "kept" = an email (or a sent draft) settled it; "removed" = the user
    # deleted the line in the app, which says nothing about whether it was kept.
    who = {"owed_by_me": "to them", "owed_to_me": "to you", "unknown": "unclear who"}
    done = [{"text": c["text"], "side": who[c["direction"]], "closed": (c["resolved_at"] or "")[:10],
             "how": "kept" if (c["resolved_email_id"] or c["resolved_chat_message_id"] or c["resolved_upload_id"]) else "removed"}
            for c in sorted((c for c in every if c["status"] == "resolved"), key=lambda c: c["resolved_at"] or "", reverse=True)[:50]]
    return {"address": address, "name": name or "", "to_them": side("owed_by_me"), "to_you": side("owed_to_me"), "unclear": side("unknown"), "done": done}


def commitments_set(con, my_addresses, thread_id, to_them="", to_you=""):
    """Replace the typed commitment lists for the contact of a thread."""
    cid, _, _ = _contact_of_thread(con, my_addresses, thread_id)
    now = db._now()
    for key, text in (("to_them", to_them), ("to_you", to_you)):
        want = _fact_lines(text)
        have = [c for c in db.commitments_as_of(con, cid, FAR) if c["status"] != "resolved" and c["direction"] == SIDES[key]]
        for c in have:
            if c["text"] not in want:
                db.resolve_commitment(con, c["id"], resolved_at=now)
        known = {c["text"] for c in have}
        for t in want:
            if t not in known:
                db.add_commitment(con, cid, t, direction=SIDES[key], opened_at=now)
    return commitments_get(con, my_addresses, thread_id)


def commitments_update(con, ctx, thread_id):
    """Reads the emails with this contact that are new since the last run and updates the list. Returns the list and what changed."""
    cid, _, _ = _contact_of_thread(con, ctx.my_addresses, thread_id)
    import commitments_in
    ctx.models.reset()
    # The user asked for this read, so it gets its own limit, five times a draft's: a whole history is read in one press.
    # The reader keeps its place, so if the limit is reached the next press continues from there.
    meter = CostMeter(lambda: ctx.models.spent, ctx.meter.warn_at * 5, ctx.meter.cap * 5)
    try:
        stats = commitments_in.check_contact(con, cid, meter.guard(ctx.models.fn("commitments")), ctx.my_addresses)
    except CostCap as ex:
        raise DraftError(str(ex) + " The emails read so far are kept. Press Update from emails again to continue.")
    except ModelError as ex:
        raise DraftError(f"The model did not return a usable list of commitments: {str(ex)[:200]}")
    except DraftError:
        raise
    except Exception as ex:
        raise DraftError(f"The model call failed, so the commitments were not updated: {str(ex)[:200]}")
    return {**commitments_get(con, ctx.my_addresses, thread_id), "stats": stats, "cost_usd": ctx.models.spent}


# ---------------------------------------------------------------- uploads: files for one contact, added in the app (M4)
# A file (PDF, .txt or .md) is read to text once and kept for the contact; the text goes into the prompt as "UPLOADED FILES FOR THIS
# CONTACT", place 5 of 8. Reading and storing existed since M3 (uploads_in.py) but only from the command line. Adding and removing take
# effect at once (there is nothing to edit, so no Save step). Removing retires the file from today; it is not erased.
def uploads_get(con, my_addresses, thread_id):
    """Files uploaded for the contact of a thread."""
    cid, address, name = _contact_of_thread(con, my_addresses, thread_id)
    return {"address": address, "name": name or "",
            "files": [{"id": u["id"], "filename": u["filename"], "chars": len(u["text"] or ""), "added": (u["created_at"] or "")[:10]} for u in db.uploads(con, cid)]}


def uploads_add(con, my_addresses, thread_id, filename, data):
    """Store an uploaded file for the contact of a thread."""
    import os, tempfile, uploads_in
    cid, _, _ = _contact_of_thread(con, my_addresses, thread_id)
    name = os.path.basename(filename or "").strip() or "file"
    if len(data or b"") > uploads_in.MAX_BYTES:
        raise DraftError("The file is larger than 10 MB.")
    path = os.path.join(tempfile.mkdtemp(), "upload" + os.path.splitext(name)[1].lower())
    try:
        with open(path, "wb") as f:
            f.write(data or b"")
        try:
            text = uploads_in.read_file(path)
        except uploads_in.UploadError as ex:
            raise DraftError(str(ex) + ".")
        except ImportError:
            raise DraftError("PDF files need the pypdf package. Install it with: pip install pypdf")
    finally:
        try:
            os.remove(path); os.rmdir(os.path.dirname(path))
        except OSError:
            pass
    db.add_upload(con, cid, name[:200], text)
    return uploads_get(con, my_addresses, thread_id)


def uploads_remove(con, my_addresses, thread_id, upload_id):
    """Remove an uploaded file from the contact of a thread."""
    cid, _, _ = _contact_of_thread(con, my_addresses, thread_id)
    if not any(u["id"] == int(upload_id) for u in db.uploads(con, cid)):
        raise DraftError("That file is not in this contact's uploads.")
    db.remove_upload(con, int(upload_id))
    return uploads_get(con, my_addresses, thread_id)


# ---------------------------------------------------------------- memory: facts kept about one contact (M4, list item 3c)
# Short lasting facts about the contact (role, preferences, background), one per line. They go into the prompt as "OTHER MEMORY ABOUT THIS
# CONTACT", place 7 of 8 in the priority order, which existed since M3 but was only filled in the test cases. The user edits the list in
# the Context pop-over. Saving compares the lines with what is stored: a line that is gone is retired from today (not erased, so an older
# draft's record still holds), a new line is added with today's date. "Suggest facts" proposes lines to add; nothing is saved by it.
def _fact_lines(text):
    """Split typed text into clean fact lines, dropping bullets and leading dates."""
    out = []
    for line in (text or "").splitlines():
        t = re.sub(r"^\s*[-*•]\s*", "", line).strip()
        t = re.sub(r"^\d{4}-\d{2}-\d{2}\s+", "", t)       # the date shown in front of a commitment is not part of its text
        if t and t not in out:
            out.append(t[:300])
    return out[:60]


# The summary (list item 3c.i) is a short running text about the contact: who they are, how things developed, where they stand. It is stored
# as one memory fact that starts with "Summary: ", so it reaches the prompt through the same memory section, with no new table.
SUM_PREFIX = "Summary: "


def memory_get(con, my_addresses, thread_id):
    """The summary and remembered facts for the contact of a thread."""
    cid, address, name = _contact_of_thread(con, my_addresses, thread_id)
    rows = [f["fact"] for f in db.memory_facts(con, cid)]
    summary = next((f[len(SUM_PREFIX):] for f in rows if f.startswith(SUM_PREFIX)), "")
    facts = [f for f in rows if not f.startswith(SUM_PREFIX)]
    return {"address": address, "name": name or "", "summary": summary, "facts": facts, "text": "\n".join("- " + f for f in facts)}


def memory_set(con, my_addresses, thread_id, text, summary=""):
    """Replace the remembered facts and summary for the contact of a thread."""
    cid, _, _ = _contact_of_thread(con, my_addresses, thread_id)
    want = [t for t in _fact_lines(text) if not t.startswith(SUM_PREFIX)]
    summary = " ".join(str(summary or "").split())[:1500]
    if summary:
        want.append(SUM_PREFIX + summary)
    have = list(db.memory_facts(con, cid))
    for f in have:
        if f["fact"] not in want:
            db.remove_memory_fact(con, f["id"])
    known = {f["fact"] for f in have}
    for t in want:
        if t not in known:
            db.add_memory_fact(con, cid, db._now(), t, source_text="written by the user in the app")
    return memory_get(con, my_addresses, thread_id)


def _emails_with(con, ctx, address, limit):
    """The latest emails with one contact as text for a suggestion call: date, who wrote it, subject, the part they wrote."""
    mine = {a.lower() for a in ctx.my_addresses}
    lines = []
    for e in list(db.contact_pool(con, address))[-limit:]:
        s = con.execute("SELECT address FROM participants WHERE email_id=? AND role='from'", (e["id"],)).fetchone()
        who = "ME" if s and s["address"] in mine else "THEM"
        lines.append(f"{e['sent_at'][:10]} {who}: {e['subject'] or ''}\n{_own_text(e['body'])[:700]}")
    if not lines:
        raise DraftError("There are no emails with this contact to read.")
    return "\n\n".join(lines)


SUMMARY_SYSTEM = """You keep a short summary about ONE contact for an email assistant. You get recent emails between the user (ME) and the contact (THEM), oldest first, and the summary the user already has.
Propose sentences to ADD to the summary: at most 4 short plain sentences, no dashes or lists. It is a summary of the user's relationship with this contact as the emails show it: how the two know each other, what has happened between them so far and where things stand now. Facts about the person (role, organisation, preferences) are kept separately, so leave those out unless needed to follow the story.
Only what the emails state. Do not repeat or reword what the summary already says; if nothing is missing, return an empty string.
Answer with JSON only: {"add":"..."}"""


def summary_suggest(con, ctx, thread_id, current="", limit=40):
    """Proposes sentences to add to the contact's summary, from the latest emails with this contact. Saves nothing."""
    _, address, _ = _contact_of_thread(con, ctx.my_addresses, thread_id)
    user = f"SUMMARY THE USER ALREADY HAS:\n{(current or '').strip()[:2000] or '(none yet)'}\n\nEMAILS:\n\n" + _emails_with(con, ctx, address, limit)
    return {"add": _ask_add(ctx, SUMMARY_SYSTEM, user, "summary"), "cost_usd": ctx.models.spent}


MEMORY_SYSTEM = """You keep a short memory about ONE contact for an email assistant. You get recent emails between the user (ME) and the contact (THEM), oldest first, and the facts the user already has.
Propose facts to ADD: at most 8 short lines, each starting with a dash. Lasting facts about the person that help write future emails: who they are, their role and organisation, people around them, preferences and habits. The story of the relationship is kept separately in a summary, so leave that out.
No promises or to-dos (those are kept as commitments), nothing that is only true for a day, and nothing the emails do not state.
Do not repeat or reword a fact the user already has; if nothing is missing, return an empty string.
Answer with JSON only: {"add":"- ...\\n- ..."}"""


def memory_suggest(con, ctx, thread_id, current="", limit=40):
    """Proposes facts to add to the contact's memory, from the latest emails with this contact. Saves nothing."""
    _, address, _ = _contact_of_thread(con, ctx.my_addresses, thread_id)
    user = f"FACTS THE USER ALREADY HAS:\n{(current or '').strip()[:4000] or '(none yet)'}\n\nEMAILS:\n\n" + _emails_with(con, ctx, address, limit)
    return {"add": _ask_add(ctx, MEMORY_SYSTEM, user, "memory suggestion"), "cost_usd": ctx.models.spent}


# ---------------------------------------------------------------- global instructions and rules, and your writing style (M4)
# Global rules apply to every contact (lowest priority in the prompt). The user edits them in the Context pop-over, like the contact's.
# "Generate writing style" makes one model call over the user's own latest sent emails and proposes style instructions; the user edits
# and saves them as part of the global rules. Nothing is saved by the generate call.
def global_get(con):
    """The global rules text."""
    return {"text": db.global_rules(con)}


def global_set(con, text):
    """Replace the global rules text."""
    db.set_global_rules(con, str(text or "").strip()[:8000])
    return global_get(con)


STYLE_SYSTEM = """You describe how the user writes emails, so that an assistant can write in the user's voice. You get emails the user sent, newest first, to different people, and the instructions the user has already written.
Propose lines to ADD: at most 8 short lines, each starting with a dash, about greeting, sign-off, usual length, tone, sentence style, formatting habits, and which language is used when (if more than one).
Do not repeat or reword anything the user already wrote; if nothing is missing, return an empty string.
Only what the emails show. Describe habits, not content: no names, companies, facts or plans from the emails.
Answer with JSON only: {"add":"- ...\n- ..."}"""


def _own_text(body):
    """The part of a sent email the user wrote: cut at the quoted email below it."""
    out = []
    for line in (body or "").splitlines():
        t = line.strip()
        if t.startswith(">") or re.match(r"^(On .+ wrote:|Den .+ skrev .+:|From: .+|-----Original Message-----)", t):
            break
        out.append(line)
    return " ".join(" ".join(out).split())


def style_suggest(con, ctx, n=50, current=""):
    """Proposes writing-style lines to add to the global instructions, from the user's latest n sent emails. Saves nothing."""
    try:
        n = max(5, min(200, int(n)))
    except Exception:
        n = 50
    mine = [a.lower() for a in ctx.my_addresses]
    if not mine:
        raise DraftError("Your own email address is not known, so your sent emails cannot be found.")
    rows = con.execute("SELECT e.sent_at, e.body FROM emails e JOIN participants p ON p.email_id = e.id AND p.role='from' "
                       "WHERE p.address IN (%s) ORDER BY e.sent_at DESC LIMIT ?" % ",".join("?" * len(mine)), (*mine, n)).fetchall()
    texts = [t for t in (_own_text(r["body"])[:600] for r in rows) if len(t) > 20]
    if len(texts) < 3:
        raise DraftError("There are too few emails sent by you to describe your writing style.")
    user = f"ALREADY WRITTEN BY THE USER:\n{(current or '').strip()[:4000] or '(nothing yet)'}\n\nEMAILS I SENT:\n\n" + "\n\n---\n\n".join(texts)
    add = _ask_add(ctx, STYLE_SYSTEM, user, "writing style")
    return {"add": add, "emails_used": len(texts), "cost_usd": ctx.models.spent}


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
