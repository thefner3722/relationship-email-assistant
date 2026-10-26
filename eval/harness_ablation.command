#!/bin/bash
# Finishes the re-rank arm: reruns only the 3 long-history cases that failed (c009, c016, c032) after the labeling fix.
# The other arm (no re-rank) for these 9 cases is run 2 (20261025-115147), which used the same labeling. Stops by itself at $4.
cd "$(dirname "$0")"
LONG=c009,c011,c016,c017,c019,c023,c025,c028,c032
python3 -u harness.py --system assistant_rerank --split dev --cases $LONG --resume 20261025-133132 --max-usd 4 --report-by bucket 2>&1 | tee -a harness_25.log
echo; echo "Done. Tell Claude. You can close this window."
