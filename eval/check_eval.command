#!/bin/bash
cd "$(dirname "$0")"
( python3 harness.py --system simple --split dev --limit 2 ) 2>&1 | tee check_eval.log
echo; echo "Done. You can close this window."; read -n 1
