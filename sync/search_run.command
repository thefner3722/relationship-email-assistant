#!/bin/bash
cd "$(dirname "$0")"
python3 -u search_run.py 2>&1 | tee search_run.log
echo; echo "Done. Paste the two tables to Claude. You can close this window."
