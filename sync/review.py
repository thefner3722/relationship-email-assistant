"""Review: the context audit and the approval gate.

Audit   exactly what the model was given for a draft (the frozen copy saved with it) and what it cost (from the request log).
Gate    nothing reaches Gmail until you approve. Approving creates a Gmail draft; the email is never sent from here.
        Rejecting saves nothing to Gmail.
"""
import db, gmail_draft, commitments_in, drafting
from assemble import render_audit
from models import totals_for_message
from drafting import DraftError


def audit_data(con, draft_id):
    """Everything stored about a draft: frozen context, totals, trace and edits."""
    d, frozen = drafting._draft_info(con, draft_id)
    if not frozen.get("user"):
        raise DraftError("This draft has no saved context.")
    totals = totals_for_message(con, draft_id)
    src = frozen.get("source_draft")                      # a version made from another one (your edit, accepted edits):
    if src and src != draft_id:                           # the model calls that made the context were logged on the source
        t2 = totals_for_message(con, src)
        totals = {k: totals[k] + t2[k] for k in totals}
    version = next(x["version"] for x in db.list_drafts(con, d["session_id"]) if x["id"] == draft_id)
    return {"frozen": frozen, "totals": totals, "approved": bool(d["approved"]), "version": version,
            "gmail_draft_id": db.gmail_draft_for(con, draft_id)}


def audit_text(con, draft_id, full=False):
    """Human-readable audit of a draft, short or full."""
    a = audit_data(con, draft_id)
    t = a["totals"]
    edited = " (made by you or from accepted edits; the cost includes the draft it came from)" if a["frozen"].get("edited_by") or a["frozen"].get("accepted_edits") else ""
    head = (f"Draft {draft_id}, version {a['version']}{edited}. Cost of the calls that made it: {t['calls']} calls, {t['tokens_in']} tokens in, "
            f"{t['tokens_out']} out, ${t['usd']:.4f}.   Saved to Gmail: {'yes' if a['approved'] else 'no'}")
    return head + "\n" + render_audit(a["frozen"], full=full)


def approve(con, ctx, draft_id, gmail_service):
    """You approved this draft. Creates the Gmail draft, marks it approved, then records any new promises it makes.
    If Gmail fails, nothing is marked approved and you see the reason."""
    d, frozen = drafting._draft_info(con, draft_id)
    if d["approved"]:
        raise DraftError("This draft is already saved to Gmail.")
    if gmail_service is None:
        raise DraftError("Gmail write access is not set up yet, so nothing was saved. See the setup steps.")
    inc = frozen.get("incoming")
    if not inc:
        raise DraftError("This draft has no saved reply details (who to, subject).")
    to = gmail_draft.address_of(inc.get("sender"))
    thread_id = d["thread_id"][len("gmail:"):] if d["thread_id"] and d["thread_id"].startswith("gmail:") else None
    try:
        gid = gmail_draft.create_draft(gmail_service, to, gmail_draft.reply_subject(inc.get("subject")), d["content"], thread_id)
    except Exception as ex:
        raise DraftError(f"Gmail did not save the draft, so nothing was saved: {str(ex)[:200]}")
    db.approve_draft(con, draft_id)
    db.save_gmail_draft(con, draft_id, gid)
    commitments, problem = None, ""
    try:
        ctx.models.reset()
        commitments = commitments_in.check_draft(con, d["contact_id"], draft_id, ctx.models.fn("commitments"))
        ctx.models.attach_to_message(draft_id)
    except Exception as ex:                       # the draft is already in Gmail; do not lose that
        problem = f"The draft is in Gmail, but the promise check failed: {str(ex)[:150]}"
    return {"gmail_draft_id": gid, "to": to, "commitments": commitments, "problem": problem,
            "message": f"Saved as a draft in Gmail for {to}. Open Gmail to read it and press Send yourself."}


def reject(con, draft_id):
    """You rejected this draft. Nothing is saved to Gmail."""
    drafting._draft_info(con, draft_id)
    return {"message": "Not saved to Gmail."}



# ---------------------------------------------------------------- observability page (M4, asked for by the TA on Nov 22)
STEP_LABEL = {"request": "Request received", "commitments_update": "Commitments updated from new emails", "retrieval": "Search for earlier emails",
              "context": "Context built", "model_call": "Model call", "search_tool": "Extra searches asked for by the model",
              "output": "Draft saved", "error": "Request failed"}


def _step_status(step, detail):
    """ok, skipped or failed, with the reason when it is not ok."""
    if step == "error":
        return "failed", detail.get("message", "")
    if detail.get("error"):
        return "failed", str(detail["error"])
    if detail.get("stopped_early"):
        return "skipped", str(detail["stopped_early"])
    if step == "retrieval" and not detail.get("ran"):
        return "skipped", "No search was needed or set up: the context is built from the thread and the saved context alone."
    return "ok", ""


def trace_summary(con, trace_id, steps=None):
    """One line about one draft request: what was asked, for whom, how long it took, what it cost and whether it worked."""
    steps = steps if steps is not None else db.trace_by_id(con, trace_id)
    by = {}
    for s in steps:
        by.setdefault(s["step"], s)
    req, out = (by.get("request") or {}).get("detail", {}), (by.get("output") or {}).get("detail", {})
    calls = [s for s in steps if s["step"] == "model_call"]
    failed = [s for s in steps if _step_status(s["step"], s["detail"])[0] == "failed"]
    subject = ""
    if req.get("answering_email"):
        brief = db.emails_brief(con, [req["answering_email"]])
        subject = brief[0]["subject"] if brief else ""
    return {"trace_id": trace_id, "started_at": steps[0]["at"] if steps else "", "kind": req.get("kind", ""), "contact": req.get("contact", ""),
            "subject": subject, "thread": req.get("thread"), "draft_id": next((s["draft_id"] for s in steps if s["draft_id"]), None),
            "version": out.get("version"), "steps": len(steps), "model_calls": len(calls), "total_ms": max((s["ms"] for s in steps), default=0),
            "cost_usd": out.get("cost_usd", round(sum(float(c["detail"].get("cost_usd") or 0) for c in calls), 5)),
            "status": "failed" if failed or "output" not in by else "ok"}


def trace_summaries(con, limit=200):
    """Summaries of the most recent traces."""
    return [trace_summary(con, tid) for tid in db.trace_ids(con, limit)]


def trace_detail(con, trace_id):
    """Everything about one draft request for the observability page: each step with its status, and the lists behind the counts
    (which emails the search found, which items of each context section went into the prompt and which were left out)."""
    steps = db.trace_by_id(con, trace_id)
    if not steps:
        raise DraftError("That request is not in the log.")
    summary = trace_summary(con, trace_id, steps)
    sections = []
    if summary["draft_id"]:
        try:
            _, frozen = drafting._draft_info(con, summary["draft_id"])
            sections = [{"source": a["source"], "title": a["title"], "included": a["included"], "available": a["available"], "dropped": a["dropped"],
                         "tokens": a["tokens"], "never_cut": a["never_cut"],
                         "items": [{"title": i.get("title", ""), "meta": i.get("meta", ""), "in": i.get("in", True)} for i in a.get("items", [])]}
                        for a in frozen.get("audit", [])]
        except DraftError:
            pass
    out = []
    for s in steps:
        status, why = _step_status(s["step"], s["detail"])
        row = {"step": s["step"], "label": STEP_LABEL.get(s["step"], s["step"]), "ms": s["ms"], "at": s["at"], "status": status, "why": why, "detail": s["detail"]}
        if s["step"] == "retrieval":
            row["emails"] = db.emails_brief(con, s["detail"].get("email_ids") or [])
        if s["step"] == "context":
            row["sections"] = sections
        out.append(row)
    return {"summary": summary, "steps": out}
