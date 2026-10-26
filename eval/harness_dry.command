#!/bin/bash
# 5-case dry run of the assistant (today's mix, and with the cheap re-ranker). Stops by itself at $4.
cd "$(dirname "$0")"
for S in assistant assistant_rerank; do
  python3 -u harness.py --system $S --split dev --limit 5 --max-usd 4 2>&1 | tee -a harness_dry.log
done
echo; echo "Done. Tell Claude. You can close this window."
