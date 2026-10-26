"""Review: the context audit and the approval gate.

Audit   exactly what the model was given for a draft (the frozen copy saved with it) and what it cost (from the request log).
Gate    nothing reaches Gmail until you approve. Approving creates a Gmail draft; the email is never sent from here.
        Rejecting saves nothing to Gmail.
"""
import json
import db, gmail_draft, commitments_in, drafting
from assemble import render_audit
from models import totals_for_message
from drafting import DraftError


def audit_data(con, draft_id):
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
