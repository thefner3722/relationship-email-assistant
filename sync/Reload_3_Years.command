#!/bin/bash
# Makes the app walk back through the last three years of Gmail again. Mail already stored is skipped (not downloaded again),
# so only gaps are filled. Your database is backed up first. Nothing is deleted and nothing is written to Gmail.
cd "$(dirname "$0")"
pkill -f "Open_Email_Assistant_loop" 2>/dev/null
pkill -f launcher.py 2>/dev/null
sleep 2
DB="$HOME/Library/Application Support/EmailAssistant/assistant.db"
[ -f "$DB" ] || { echo "No database at $DB. Stopping."; exit 1; }
cp "$DB" "$DB.before-reload-$(date +%Y%m%d-%H%M%S)" || exit 1
python3 - "$DB" <<'PY' || exit 1
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
print("check:", c.execute("pragma quick_check(1)").fetchone()[0])
c.execute("CREATE TABLE IF NOT EXISTS sync_state (key TEXT PRIMARY KEY, value TEXT)")
c.execute("DELETE FROM sync_state WHERE key='walk_v2'")   # the loader then restarts from today and walks back three years
c.commit()
print("Done: the loader will walk back from today.")
PY
echo "Starting the app. It loads older mail in steps; you can use it meanwhile."
bash ./Open_Email_Assistant.command
