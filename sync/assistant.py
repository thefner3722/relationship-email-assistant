"""The relationship email assistant, command line.

  python3 assistant.py inbox                      threads waiting for your reply (last 14 days)
  python3 assistant.py draft <thread_id>          write a reply (add --request "..." to give instructions)
  python3 assistant.py show <thread_id>           the thread, your draft versions and any proposed edits
  python3 assistant.py revise <draft_id> "make it shorter"
  python3 assistant.py edit <draft_id> --file reply.txt      (or --text "...")  you edited the draft yourself
  python3 assistant.py accept <draft_id>          apply the critic's proposed edits (all), or --only 1,3
  python3 assistant.py audit <draft_id> [--full]  exactly what the model was given, and what it cost
  python3 assistant.py approve <draft_id>         save it as a DRAFT in Gmail (never sends; you press Send in Gmail)
  python3 assistant.py reject <draft_id>          nothing is saved to Gmail

Your own addresses: --me a@x.com,b@y.com or the ASSISTANT_ME environment variable.
Database: assistant.db, or the file in ASSISTANT_DB.
"""
import argparse, os, sys
import db, drafting, review
from drafting import DraftError


def my_addresses(a):
    """The user's own addresses from --me or ASSISTANT_ME, lower-cased; exits with a message if none."""
    raw = a.me or os.environ.get("ASSISTANT_ME", "")
    out = [x.strip().lower() for x in raw.split(",") if x.strip()]
    if not out:
        sys.exit("Say which addresses are yours, for example:  --me you@gmail.com,you@alias.com\n"
                 "(or set ASSISTANT_ME once)")
    return out


def make_ctx(con, a):
    """Build the drafting context (models, addresses, search and critic settings) from the parsed arguments."""
    from models import real_models
    models = real_models(con)
    ctx = drafting.Ctx(models, my_addresses(a), use_search_tool=not a.no_search_tool, max_rounds=2 if a.critic else 0,
                       retriever_factory=lambda address: drafting.make_retriever(con, address, models, rerank=a.rerank, rerank_pool=100, rerank_role="rerank_small", time_weight=a.time_weight))
    return ctx


def show_result(r, edits_hint=True):
    """Print a draft result with its notice, warning and pending edits."""
    print(f"\nDRAFT {r['draft_id']} (version {r['version']})\n{'-' * 60}\n{r['body']}\n{'-' * 60}")
    if r.get("notice"):
        print("NOTICE:", r["notice"])
    if r.get("warning"):
        print("WARNING:", r["warning"])
    if r.get("critic_failed"):
        print("NOTE: the critic failed, so this draft was not reviewed.")
    if r.get("searches"):
        print("The model searched your emails for:", "; ".join(r["searches"]))
    if r.get("quiet_edits"):
        print(f"The critic fixed {r['quiet_edits']} thing(s) quietly in {r['rounds']} round(s). `audit {r['draft_id']}` shows the context.")
    if r.get("pending_edits"):
        print("\nThe critic proposes these edits (nothing is applied until you accept):")
        for p in r["pending_edits"]:
            print(f"  {p['position'] + 1}. [-{p['old_text']}-]{{+{p['new_text']}+}}   {p['reason'] or ''}")
        print(f"\nAccept all:  python3 assistant.py accept {r['draft_id']}     Some:  ... accept {r['draft_id']} --only 1,2")
    if "cost_usd" in r:
        print(f"\nThis request cost about ${r['cost_usd']:.3f} ({r['calls']} model calls).")
    print(f"Next:  audit {r['draft_id']}   |   revise {r['draft_id']} \"...\"   |   approve {r['draft_id']}")


def main(argv=None):
    """Command line entry point for drafting and revising from the terminal."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--me", help="your email addresses, comma separated")
    ap.add_argument("--no-search-tool", action="store_true", help="the model may not search while drafting")
    ap.add_argument("--critic", action="store_true", help="run the critic on every fresh draft (default off: it doubles the draft cost)")
    ap.add_argument("--rerank", action="store_true", help="turn on re-rank (default off: a small model re-ranks 100 results; about 2x cost and time)")
    ap.add_argument("--time-weight", type=float, default=0.0)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("inbox"); p.add_argument("--days", type=int, default=14)
    p = sub.add_parser("show"); p.add_argument("thread_id")
    p = sub.add_parser("draft"); p.add_argument("thread_id"); p.add_argument("--request", default=""); p.add_argument("--new-chat", action="store_true")
    p = sub.add_parser("revise"); p.add_argument("draft_id", type=int); p.add_argument("request")
    p = sub.add_parser("edit"); p.add_argument("draft_id", type=int); p.add_argument("--file"); p.add_argument("--text")
    p = sub.add_parser("accept"); p.add_argument("draft_id", type=int); p.add_argument("--only")
    p = sub.add_parser("audit"); p.add_argument("draft_id", type=int); p.add_argument("--full", action="store_true")
    p = sub.add_parser("approve"); p.add_argument("draft_id", type=int); p.add_argument("--yes", action="store_true")
    p = sub.add_parser("reject"); p.add_argument("draft_id", type=int)
    a = ap.parse_args(argv)
    con = db.connect(db.default_path())
    try:
        if a.cmd == "inbox":
            rows = drafting.inbox(con, my_addresses(a), a.days)
            if not rows:
                print("Nothing is waiting for your reply in that time.")
            for r in rows:
                tag = "saved to Gmail" if r["approved"] else (f"{r['drafts']} draft(s)" if r["drafts"] else "no draft yet")
                print(f"{r['last_at'][:16]}  {r['sender'][:34]:34} {r['subject'][:44]:44} [{tag}]\n    thread: {r['thread_id']}")
        elif a.cmd == "show":
            v = drafting.thread_view(con, a.thread_id, my_addresses(a))
            for e in v["emails"]:
                print(f"{e['sent_at'][:16]}  {'YOU' if e['mine'] else e['from']}  |  {e['subject']}\n{(e['body'] or '').strip()[:600]}\n")
            for dr in v["drafts"]:
                print(f"Draft {dr['id']} v{dr['version']} by {dr['by']}{' [saved to Gmail]' if dr['approved'] else ''}\n{dr['content']}\n")
            if v["pending_edits"]:
                print("Proposed edits on the newest draft:\n" + v["drafts"][-1]["markup"])
        elif a.cmd == "draft":
            ctx = make_ctx(con, a)
            show_result(drafting.write_reply(con, ctx, a.thread_id, a.request, new_session=a.new_chat))
        elif a.cmd == "revise":
            show_result(drafting.revise(con, make_ctx(con, a), a.draft_id, a.request))
        elif a.cmd == "edit":
            if bool(a.file) == bool(a.text):
                sys.exit("Give the new text with --file path.txt or --text \"...\" (one of them).")
            body = open(a.file).read() if a.file else a.text
            show_result(drafting.save_user_edit(con, make_ctx(con, a), a.draft_id, body))
        elif a.cmd == "accept":
            only = [int(x) - 1 for x in a.only.split(",")] if a.only else None
            r = drafting.accept_edits(con, a.draft_id, only)
            print(f"Applied {r['applied']} edit(s) ({r['skipped']} skipped). New version {r['version']} is draft {r['draft_id']}:\n\n{r['body']}")
        elif a.cmd == "audit":
            print(review.audit_text(con, a.draft_id, full=a.full))
        elif a.cmd == "approve":
            d, _ = drafting._draft_info(con, a.draft_id)
            print(f"Draft {a.draft_id}:\n\n{d['content']}\n")
            if not a.yes and input("Save this as a draft in Gmail? You will still press Send yourself. (y/n) ").strip().lower() != "y":
                print(review.reject(con, a.draft_id)["message"]); return
            from gmail_draft import compose_service
            try:
                service = compose_service()
            except Exception as ex:
                service = None
                print("Could not log in to Gmail with permission to create drafts:", str(ex)[:200])
            r = review.approve(con, make_ctx(con, a), a.draft_id, service)
            print(r["message"])
            if r["problem"]:
                print(r["problem"])
            if r["commitments"]:
                print("Promises recorded from this draft:", r["commitments"])
        elif a.cmd == "reject":
            print(review.reject(con, a.draft_id)["message"])
    except DraftError as ex:
        print("\n" + str(ex))
        sys.exit(1)


if __name__ == "__main__":
    main()
