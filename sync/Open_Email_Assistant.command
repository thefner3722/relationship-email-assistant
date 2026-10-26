#!/bin/bash
cd "$(dirname "$0")"
pkill -f "Open_Email_Assistant_loop" 2>/dev/null
pkill -f launcher.py 2>/dev/null
sleep 1
# the database lives outside the Desktop folder, because cloud sync damaged it there
export ASSISTANT_DB="$HOME/Library/Application Support/EmailAssistant/assistant.db"
# runs the app again whenever it stops (for example when the code is updated); keeps going if you close this window
nohup bash -c 'Open_Email_Assistant_loop=1; export ASSISTANT_RELOADED=1; while true; do python3 launcher.py >> app.log 2>&1; sleep 1; done' > /dev/null 2>&1 &
sleep 3
open http://127.0.0.1:5057
echo "The email assistant is running. You can close this window."
