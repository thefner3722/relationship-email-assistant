"""Start the whole app: python3 launcher.py   (or double-click start.command)

Opens your browser on the app, logs in to Gmail (first time only), and keeps your mail up to date in the background,
including loading the last two years of mail in steps. Your addresses are asked once and remembered in assistant_config.json.
  --no-history   only new mail, do not load older mail     --no-sync   do not talk to Gmail at all
"""
import argparse, json, os, sys, threading, time, webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = "assistant_config.json"


def load_me(arg=None):
    """Your own addresses: --me, else assistant_config.json, else ask once and save."""
    if arg:
        me = [x.strip().lower() for x in arg.split(",") if x.strip()]
    elif os.path.exists(CONFIG):
        me = json.load(open(CONFIG)).get("me", [])
    else:
        me = []
    if not me:
        raw = input("Your email addresses, comma separated (asked once): ")
        me = [x.strip().lower() for x in raw.split(",") if x.strip()]
        if not me:
            sys.exit("I need at least one address of yours.")
    json.dump({"me": me}, open(CONFIG, "w"))
    return me


def watch_code():
    """Live editing: when any .py file changes, check it compiles and restart this app in place (the browser tab reloads itself)."""
    import py_compile
    def stamp():
        return {f: os.path.getmtime(os.path.join(HERE, f)) for f in os.listdir(HERE) if f.endswith(".py")}
    seen = stamp()
    while True:
        time.sleep(1)
        try:
            now = stamp()
            if now == seen:
                continue
            time.sleep(1.5)                                  # let a multi-file update finish
            now = stamp()
            for f in now:
                py_compile.compile(os.path.join(HERE, f), doraise=True)
            print("Code changed, restarting…", flush=True)
            os._exit(75)                                     # the start script runs this again straight away
        except Exception as ex:
            print("Code change not applied yet:", str(ex)[:150], flush=True)
            seen = stamp()


def main():
    """Start the background Gmail sync and the web app together."""
    os.chdir(HERE)
    sys.path.insert(0, HERE)
    import db, drafting, webapp
    from syncer import Syncer
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--me"); ap.add_argument("--port", type=int, default=5057)
    ap.add_argument("--no-history", action="store_true"); ap.add_argument("--no-sync", action="store_true")
    ap.add_argument("--critic", action="store_true", help="run the critic on every fresh draft (default off: it doubles the draft cost)")
    ap.add_argument("--rerank", action="store_true", help="turn on re-rank (default off; about 2x cost and time)")
    a = ap.parse_args()
    me = load_me(a.me)
    path = db.default_path()
    db.connect(path).close()

    syncer = None
    if not a.no_sync:
        try:
            import gmail_sync
            service = gmail_sync.google_service()                    # first time: your browser opens for the Gmail login
            syncer = Syncer(path, me, service, history=not a.no_history)
            syncer.start()
        except Exception as ex:
            print("Could not connect to Gmail, so the app opens without syncing:", str(ex)[:200])

    def ctx_factory(con):
        from models import real_models
        models = real_models(con)
        return drafting.Ctx(models, me, max_rounds=2 if a.critic else 0, retriever_factory=lambda address: drafting.make_retriever(con, address, models, rerank=a.rerank, rerank_pool=100, rerank_role="rerank_small"))

    def gmail_factory():
        from gmail_draft import compose_service
        return compose_service()

    app = webapp.create_app(path, ctx_factory, gmail_factory, me, status_fn=(syncer.status if syncer else None))
    url = f"http://127.0.0.1:{a.port}"
    if not os.environ.get("ASSISTANT_RELOADED"):
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    threading.Thread(target=watch_code, daemon=True).start()
    print(f"The app is at {url}  (it opens in your browser). Keep this window open. Ctrl+C stops it.")
    app.run(host="127.0.0.1", port=a.port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
