#!/bin/bash
# Runs the command line once on a COPY of the public Enron data and saves the output for the README.
# One draft costs a few cents (OpenAI key from .env). Nothing touches Gmail or your own mail.
cd "$(dirname "$0")"
DB="$HOME/Library/Application Support/EmailAssistantDemo/example.db"
mkdir -p "$(dirname "$DB")"; rm -f "$DB"
python3 make_demo_db.py "$DB" || exit 1
export ASSISTANT_DB="$DB"
export ASSISTANT_ME=vince.kaminski@enron.com,j.kaminski@enron.com,vkaminski@aol.com
OUT=example_output.txt
{
  echo '$ python3 assistant.py inbox --days 36500'
  python3 assistant.py inbox --days 36500 2>&1 | head -6
  TID=$(python3 assistant.py inbox --days 36500 2>&1 | grep -m1 "thread:" | sed 's/.*thread: //')
  echo
  echo "\$ python3 assistant.py draft \"$TID\""
  python3 assistant.py draft "$TID" 2>&1
} > "$OUT"
echo "Done. The output is in sync/example_output.txt. Tell Claude."
