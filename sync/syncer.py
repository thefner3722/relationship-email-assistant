"""Keeps your database in step with Gmail in the background, so the app just opens and your mail is there.

Each round (Syncer.run_once):
  1. new mail          everything since the newest stored email
  2. HTML versions     for stored emails that have none yet (one-time; emails with no HTML are marked and not asked again)
  3. older mail        the next chunk of history, newest first, until the whole mailbox is stored
Then it waits and checks for new mail again. If anything fails (no network, Gmail limit) the app shows why and tries again.
status() is what the web page shows. Reading Gmail only: nothing here writes to Gmail.
"""
import threading, time
from datetime import datetime, timedelta
import db, gmail_sync


class Syncer:
    """Background Gmail sync: pulls new mail into the database on a timer and reports its status."""
    def __init__(self, db_path, my_addresses, service, every=300, chunk=500, history=True, max_years=3, sleep=time.sleep, now=time.time):
        self.db_path, self.me, self.service = db_path, my_addresses, service
        self.every, self.chunk, self.history, self.sleep, self.now = every, chunk, history, sleep, now
        self.max_years = max_years                           # do not load mail older than this many years (None = everything)
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.s = {"phase": "starting", "message": "Starting…", "error": "", "history_done": not history, "checked_at": None, "round": 0}

    def _set(self, **kw):
        """Update status fields."""
        with self.lock:
            self.s.update(kw)

    def status(self):
        """Current sync status as a dict."""
        con = db.connect(self.db_path)
        try:
            n = con.execute("SELECT COUNT(*) c FROM emails WHERE source='gmail'").fetchone()["c"]
        finally:
            con.close()
        with self.lock:
            return {**self.s, "emails": n}

    def _cursor(self, con):
        """Where the older-mail loading has got to (a date). It is kept apart from the oldest stored email, because mail loaded
        from your folders can be years old and would otherwise make the loader think everything newer was already stored."""
        con.execute("CREATE TABLE IF NOT EXISTS sync_state (key TEXT PRIMARY KEY, value TEXT)")
        if not con.execute("SELECT 1 FROM sync_state WHERE key='walk_v2'").fetchone():
            # one-time: an older version of the loader could jump over whole stretches of time. Walk back again from today;
            # threads already stored are skipped without being downloaded, so only the gaps are filled.
            self._save_cursor(con, datetime.fromtimestamp(self.now()).strftime("%Y-%m-%d"))
            con.execute("INSERT INTO sync_state(key, value) VALUES('walk_v2', '1')"); con.commit()
        row = con.execute("SELECT value FROM sync_state WHERE key='history_before'").fetchone()
        if row:
            return row["value"]
        newest = con.execute("SELECT MAX(sent_at) AS m FROM emails WHERE source='gmail'").fetchone()["m"]
        start = (datetime.fromisoformat(newest) - timedelta(days=30)) if newest else datetime.now()
        return start.strftime("%Y-%m-%d")

    def _save_cursor(self, con, value):
        """Store the Gmail history cursor."""
        con.execute("INSERT INTO sync_state(key, value) VALUES('history_before', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (value,))
        con.commit()

    def run_once(self):
        """One full round. Returns True if anything new was stored."""
        con = db.connect(self.db_path)
        stored = 0
        try:
            self._set(phase="new", message="Checking Gmail for new mail…", error="")
            r = gmail_sync.sync(self.service, con, self.me, ask=lambda q: "n", sleep=self.sleep, say=lambda *_: None)
            stored += r["new"]
            self._set(phase="labels", message="Reading your Gmail folders…")
            lab = gmail_sync.sync_labels(self.service, con, sleep=self.sleep, say=lambda *_: None)
            self.more = 0
            if lab.get("missing"):
                self._set(phase="folders", message=f"Loading mail from your folders… {len(lab['missing'])} left")
                self.more = gmail_sync.fetch_missing(self.service, con, self.me, lab["missing"], sleep=self.sleep)
                gmail_sync.sync_labels(self.service, con, sleep=self.sleep, say=lambda *_: None)
            self._set(phase="html", message="Fetching the original look of your emails…")
            gmail_sync.backfill_html(self.service, con, sleep=self.sleep, say=lambda *_: None)
            if self.history and not self.s["history_done"]:
                self._set(phase="history", message="Loading older mail…")
                cur = self._cursor(con)
                limit = (datetime.fromtimestamp(self.now()) - timedelta(days=365 * self.max_years)).strftime("%Y-%m-%d") if self.max_years else None
                if limit and cur <= limit:                           # reached the cut-off: the mailbox is loaded as far back as wanted
                    self._set(history_done=True)
                    r = {"threads": 0, "new": 0, "oldest": None}
                else:
                    r = gmail_sync.sync(self.service, con, self.me, ask=lambda q: "n", sleep=self.sleep, say=lambda *_: None,
                                        history=True, max_threads=self.chunk, before=cur, skip_known=True, after=limit)
                stored += r["new"]
                if r["threads"] < self.chunk:                       # fewer than a full chunk left: that was the last one
                    self._set(history_done=True)
                else:
                    nxt = (r["oldest"] or cur)[:10]
                    if nxt >= cur:                                   # no progress: step one day back so it cannot loop
                        nxt = (datetime.fromisoformat(cur) - timedelta(days=1)).strftime("%Y-%m-%d")
                    self._save_cursor(con, nxt)
            self._set(phase="done" if self.s["history_done"] else "history",
                      message="Gmail is up to date" if self.s["history_done"] else "Loading older mail…", checked_at=self.now())
        finally:
            con.close()
        self._set(round=self.s["round"] + 1)
        return stored > 0

    def loop(self):
        """Sync repeatedly, sleeping between rounds."""
        while not self.stop.is_set():
            try:
                self.run_once()
            except Exception as ex:                                 # never take the app down: show it and try again
                self._set(phase="error", error=f"{type(ex).__name__}: {str(ex)[:200]}", message="Gmail sync stopped. Trying again soon.")
                self.stop.wait(60)
                continue
            self.stop.wait(1 if (not self.s["history_done"] or getattr(self, "more", 0)) else self.every)   # more history to load: go straight on

    def start(self):
        """Start the sync loop in a background thread."""
        t = threading.Thread(target=self.loop, daemon=True, name="gmail-sync")
        t.start()
        return t
