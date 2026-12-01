"""Web client for the relationship email assistant: a thin screen over the same Python code the command line uses.

  python3 webapp.py --me you@gmail.com,you@alias.com      then open http://127.0.0.1:5057

Pick a thread, write a reply, ask for changes, accept the critic's proposed edits, read the context audit,
and approve. Approving saves a DRAFT in Gmail. Nothing is ever sent from here, and there is no send button.
The page only listens on your own computer (127.0.0.1).
"""
import argparse, os, sys, traceback
from flask import Flask, jsonify, request, Response
from werkzeug.exceptions import HTTPException
import db, drafting, review
from drafting import DraftError

HERE = os.path.dirname(os.path.abspath(__file__))


def load_page():
    """The whole screen lives in page.html. It is read again on every visit, so after an edit you only refresh the browser."""
    with open(os.path.join(HERE, "page.html"), encoding="utf-8") as f:
        return f.read()


PAGE = load_page()


def create_app(db_path, ctx_factory, gmail_factory, my_addresses, status_fn=None):
    """ctx_factory(con) -> drafting.Ctx.  gmail_factory() -> a Gmail service that can create drafts, or None."""
    app = Flask(__name__)
    app.config["DB_PATH"] = db_path                 # so a test or a tool can find the database this app uses
    mine = [a.lower() for a in my_addresses]
    make_ctx = ctx_factory

    def ctx_factory(c):                    # the live app always uses the newest saved rules (see latest_rules in assemble.py)
        x = make_ctx(c); x.latest_rules = True
        return x

    def con():
        return db.connect(db_path)

    def body():
        return request.get_json(silent=True) or {}

    @app.errorhandler(DraftError)
    def draft_error(ex):
        return jsonify(error=str(ex)), 400

    @app.errorhandler(Exception)
    def other_error(ex):
        if isinstance(ex, HTTPException):
            return jsonify(error=f"{ex.code} {ex.name}"), ex.code
        traceback.print_exc()
        return jsonify(error=f"Something went wrong: {str(ex)[:200]}"), 500

    @app.get("/")
    def index():
        return Response(load_page(), mimetype="text/html")

    @app.get("/api/version")
    def version():
        return jsonify(v=max(os.path.getmtime(os.path.join(HERE, f)) for f in os.listdir(HERE) if f.endswith((".py", ".html"))))

    @app.get("/api/usage")
    def usage():
        from datetime import datetime
        r = con().execute("SELECT COALESCE(SUM(cost_usd),0) usd, COUNT(*) n FROM request_log WHERE created_at >= ?", (datetime.now().strftime("%Y-%m-%d"),)).fetchone()
        return jsonify(usd=r["usd"], calls=r["n"])

    @app.get("/api/status")
    def status():
        return jsonify(status_fn() if status_fn else {"phase": "off", "message": "Not syncing with Gmail", "emails": 0, "error": "", "history_done": True})

    @app.get("/api/inbox")
    def inbox():
        return jsonify(drafting.inbox(con(), mine, int(request.args.get("days", 14))))

    @app.get("/api/labels")
    def labels():
        return jsonify([dict(r) for r in con().execute("SELECT id, name, type FROM labels ORDER BY name")])

    @app.get("/api/threads")
    def threads_all():
        a = request.args
        return jsonify(drafting.threads(con(), mine, int(a.get("days", 14)), label=a.get("label") or None, limit=a.get("limit"), q=(a.get("q") or "").strip() or None))

    @app.get("/api/thread/<path:thread_id>")
    def thread(thread_id):
        return jsonify(drafting.thread_view(con(), thread_id, mine))

    def ctx_for(c, b):
        """The context for one draft request. Applies the page's Thinking switch: on = the drafter thinks at "medium", off = "none"
        (the two settings measured in the M4 evaluation). A request without the field leaves the provider's default, as before."""
        ctx = ctx_factory(c)
        ctx.auto_commitments = bool(b.get("auto_commitments"))     # the switch in the Commitments row: read new emails for commitments before drafting
        t = getattr(ctx.models, "thinking", None)
        if t is not None and "thinking" in b:
            t["effort"] = "medium" if b.get("thinking") else "none"
        return ctx

    @app.post("/api/draft")
    def draft():
        b = body(); c = con()
        return jsonify(drafting.write_reply(c, ctx_for(c, b), b.get("thread_id", ""), b.get("request", ""), new_session=bool(b.get("new_chat")), email_id=b.get("email_id")))

    @app.post("/api/revise")
    def revise():
        b = body(); c = con()
        return jsonify(drafting.revise(c, ctx_for(c, b), int(b.get("draft_id", 0)), b.get("request", ""), b.get("current_text"), b.get("email_id")))

    @app.post("/api/explain")
    def explain():
        b = body(); c = con()
        return jsonify(drafting.explain_edits(c, ctx_factory(c), int(b.get("draft_id", 0)), b.get("edits")))

    @app.post("/api/critique")
    def critique():
        b = body(); c = con()
        return jsonify(drafting.critique_draft(c, ctx_factory(c), int(b.get("draft_id", 0))))

    @app.post("/api/discuss")
    def discuss():
        b = body(); c = con()
        return jsonify(drafting.discuss_edit(c, ctx_factory(c), int(b.get("draft_id", 0)), b.get("edit"), b.get("request", ""), b.get("history")))

    @app.post("/api/edit")
    def edit():
        b = body(); c = con()
        return jsonify(drafting.save_user_edit(c, ctx_factory(c), int(b.get("draft_id", 0)), b.get("body", "")))

    @app.post("/api/accept")
    def accept():
        b = body()
        only = b.get("only")
        return jsonify(drafting.accept_edits(con(), int(b.get("draft_id", 0)), None if only is None else [int(x) for x in only]))

    @app.get("/api/audit/<int:draft_id>")
    def audit(draft_id):
        return jsonify(text=review.audit_text(con(), draft_id, full=request.args.get("full") == "1"))

    @app.post("/api/own")
    def own():
        b = body(); c = con()
        return jsonify(drafting.write_own(c, ctx_factory(c), b.get("thread_id", ""), b.get("body", ""), b.get("email_id")))

    @app.post("/api/ask")
    def ask():
        b = body(); c = con()
        return jsonify(drafting.ask(c, ctx_factory(c), b.get("thread_id", ""), b.get("question", ""), b.get("current_text"), b.get("email_id")))

    @app.get("/api/context")
    def context():
        c = con()
        did = request.args.get("draft_id")
        if did:
            a = review.audit_data(c, int(did))["frozen"]
            return jsonify(audit=a["audit"], tokens=a["tokens"], preview=False, searches=a.get("searches", []))
        return jsonify(drafting.context_preview(c, ctx_factory(c), request.args.get("thread_id", "")))

    @app.get("/api/rules")
    def rules_get():                                   # the contact's objectives and instructions, for the editor in the Context pop-over
        return jsonify(drafting.rules_get(con(), my_addresses, request.args.get("thread_id", "")))

    @app.post("/api/rules")
    def rules_set():
        b = body()
        return jsonify(drafting.rules_set(con(), my_addresses, b.get("thread_id", ""), b.get("objectives", ""), b.get("instructions", "")))

    @app.post("/api/rules/suggest")
    def rules_suggest():
        b = body(); c = con()
        return jsonify(drafting.rules_suggest(c, ctx_factory(c), b.get("thread_id", ""), b.get("part", "instructions"), b.get("current", "")))

    @app.get("/api/commitments")
    def commitments_get():                             # open commitments with the contact, for the editor in the Context pop-over
        return jsonify(drafting.commitments_get(con(), my_addresses, request.args.get("thread_id", "")))

    @app.post("/api/commitments")
    def commitments_set():
        b = body()
        return jsonify(drafting.commitments_set(con(), my_addresses, b.get("thread_id", ""), b.get("to_them", ""), b.get("to_you", "")))

    @app.post("/api/commitments/update")
    def commitments_update():
        b = body(); c = con()
        return jsonify(drafting.commitments_update(c, ctx_factory(c), b.get("thread_id", "")))

    @app.get("/api/uploads")
    def uploads_get():                                 # files uploaded for the contact, for the Uploads row in the Context pop-over
        return jsonify(drafting.uploads_get(con(), my_addresses, request.args.get("thread_id", "")))

    @app.post("/api/uploads")
    def uploads_add():                                 # a form upload: thread_id and one file
        f = request.files.get("file")
        if f is None:
            raise DraftError("No file was sent.")
        return jsonify(drafting.uploads_add(con(), my_addresses, request.form.get("thread_id", ""), f.filename, f.read()))

    @app.post("/api/uploads/remove")
    def uploads_remove():
        b = body()
        return jsonify(drafting.uploads_remove(con(), my_addresses, b.get("thread_id", ""), b.get("id", 0)))

    @app.get("/api/memory")
    def memory_get():                                  # facts kept about the contact, for the editor in the Context pop-over
        return jsonify(drafting.memory_get(con(), my_addresses, request.args.get("thread_id", "")))

    @app.post("/api/memory")
    def memory_set():
        b = body()
        return jsonify(drafting.memory_set(con(), my_addresses, b.get("thread_id", ""), b.get("text", ""), b.get("summary", "")))

    @app.post("/api/memory/suggest")
    def memory_suggest():
        b = body(); c = con()
        return jsonify(drafting.memory_suggest(c, ctx_factory(c), b.get("thread_id", ""), b.get("current", "")))

    @app.post("/api/memory/summary")
    def memory_summary():
        b = body(); c = con()
        return jsonify(drafting.summary_suggest(c, ctx_factory(c), b.get("thread_id", ""), b.get("current", "")))

    @app.get("/api/global-rules")
    def global_get():                                  # instructions and rules for every contact, for the editor in the Context pop-over
        return jsonify(drafting.global_get(con()))

    @app.post("/api/global-rules")
    def global_set():
        return jsonify(drafting.global_set(con(), body().get("text", "")))

    @app.post("/api/global-rules/style")
    def global_style():
        b = body(); c = con()
        return jsonify(drafting.style_suggest(c, ctx_factory(c), b.get("n", 50), b.get("current", "")))

    @app.get("/api/trace")
    def trace():                                       # the step trace of one draft request (the latest one when no draft is named)
        did = request.args.get("draft_id")
        return jsonify(steps=db.trace_steps(con(), int(did) if did else None))

    @app.get("/observability")
    def observability():                               # the log of draft requests as a page (asked for by the TA): a list, and every step of each one
        with open(os.path.join(HERE, "observability.html"), encoding="utf-8") as f:
            return Response(f.read(), mimetype="text/html")

    @app.get("/api/traces")
    def traces():
        return jsonify(traces=review.trace_summaries(con()))

    @app.get("/api/traces/<trace_id>")
    def trace_one(trace_id):
        return jsonify(review.trace_detail(con(), trace_id))

    @app.post("/api/approve")
    def approve():
        b = body(); c = con()
        try:
            service = gmail_factory()
        except Exception as ex:
            raise DraftError("Could not log in to Gmail to save the draft: " + str(ex)[:200] + " (A Google login tab should open the first time; allow 'create drafts'.)")
        return jsonify(review.approve(c, ctx_factory(c), int(b.get("draft_id", 0)), service))

    @app.post("/api/reject")
    def reject():
        return jsonify(review.reject(con(), int(body().get("draft_id", 0))))

    return app


def main():
    """Command line entry point: start the web app."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--me", help="your email addresses, comma separated")
    ap.add_argument("--port", type=int, default=5057)
    ap.add_argument("--host", default="127.0.0.1", help="address to listen on. Keep 127.0.0.1 on your own computer; a container needs 0.0.0.0 so the published port is reachable")
    ap.add_argument("--critic", action="store_true", help="run the critic on every fresh draft (default off: it doubles the draft cost)")
    ap.add_argument("--rerank", action="store_true", help="turn on split + re-rank (default off; about 2x cost and time)")
    a = ap.parse_args()
    raw = a.me or os.environ.get("ASSISTANT_ME", "")
    me = [x.strip().lower() for x in raw.split(",") if x.strip()]
    if not me:
        sys.exit("Say which addresses are yours, for example:  --me you@gmail.com,you@alias.com")

    def ctx_factory(con):
        from models import real_models
        models = real_models(con)
        return drafting.Ctx(models, me, max_rounds=2 if a.critic else 0, retriever_factory=lambda address: drafting.make_retriever(con, address, models, rerank=a.rerank, rerank_pool=100, split=a.rerank, rerank_role="rerank_small"))

    def gmail_factory():
        from gmail_draft import compose_service
        return compose_service()

    app = create_app(db.default_path(), ctx_factory, gmail_factory, me)
    print(f"Open http://127.0.0.1:{a.port} in your browser. Press Ctrl+C here to stop.")
    app.run(host=a.host, port=a.port, debug=False)


if __name__ == "__main__":
    main()
