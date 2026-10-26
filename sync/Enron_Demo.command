#!/bin/bash
# Runs the web app on a COPY of the public Enron database, so screenshots never show your own mail.
# Nothing here touches Gmail or your real assistant.db. Drafts cost a few cents each (OpenAI key from .env).
cd "$(dirname "$0")"
DEMO="$HOME/Library/Application Support/EmailAssistantDemo"
mkdir -p "$DEMO"
[ -f "$DEMO/demo.db" ] || python3 make_demo_db.py "$DEMO/demo.db" || exit 1
export ASSISTANT_DB="$DEMO/demo.db"
pkill -f "webapp.py --me vince.kaminski" 2>/dev/null
sleep 1
(sleep 3; open http://127.0.0.1:5058) &
python3 webapp.py --me vince.kaminski@enron.com,j.kaminski@enron.com,vkaminski@aol.com --port 5058 --critic
