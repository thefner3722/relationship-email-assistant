#!/bin/bash
# Runs re-rank on the 16 dev cases not yet run with the final prompt (the other 9 are in 20261025-133132).
# Stops by itself at $7.
cd "$(dirname "$0")"
REST=c001,c002,c003,c004,c005,c008,c010,c015,c020,c024,c027,c029,c033,c034,c035,c036
python3 -u harness.py --system assistant_rerank --split dev --cases $REST --max-usd 7 --report-by bucket 2>&1 | tee -a harness_25.log
echo; echo "Done. Tell Claude. You can close this window."
