#!/bin/bash
# Puts the healthy backup (private/snapshot.db, made 02:54 on Sun 25 Oct) in place of the damaged assistant.db.
# The database goes to a folder that is not synced to the cloud. The damaged file is kept, renamed.
cd "$(dirname "$0")"
pkill -f "Open_Email_Assistant_loop" 2>/dev/null
pkill -f launcher.py 2>/dev/null
sleep 2
SAFE="$HOME/Library/Application Support/EmailAssistant"
STAMP=$(date +%Y%m%d-%H%M%S)
[ -f private/snapshot.db ] || { echo "private/snapshot.db is missing. Stopping."; exit 1; }
[ -f "$SAFE/assistant.db" ] && { echo "$SAFE/assistant.db already exists. Stopping so nothing is overwritten."; exit 1; }
python3 - <<'PY' || exit 1
import sqlite3, sys
c = sqlite3.connect("file:private/snapshot.db?mode=ro", uri=True)
r = c.execute("pragma quick_check(1)").fetchone()[0]
print("backup check:", r)
sys.exit(0 if r == "ok" else 1)
PY
mkdir -p "$SAFE"
cp private/snapshot.db "$SAFE/assistant.db" || exit 1
python3 - "$SAFE/assistant.db" <<'PY' || exit 1
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
print("copy check:", c.execute("pragma quick_check(1)").fetchone()[0])
print("emails:", c.execute("select count(*) from emails").fetchone()[0])
PY
for f in assistant.db assistant.db-wal assistant.db-shm; do
  [ -e "$f" ] && mv "$f" "$f.damaged-$STAMP"
done
echo "Done. The database is now in: $SAFE"
echo "Starting the app. It will fetch the newer mail from Gmail."
bash ./Open_Email_Assistant.command
