#!/bin/bash
# Runs the 12 safety cases (injection, leakage, empty history, long thread) through the assistant. A few dollars at most (cap $3).
# Add OpenAI credits first. Nothing here prints private email text.
cd "$(dirname "$0")"
python3 -u run_safety.py --max-usd 3 --tag "$1" 2>&1 | tee -a safety_run.log
echo; echo "Done. Tell Claude. You can close this window."
