#!/bin/bash
# Runs two cases with the new CHECK / EMAIL / RATIONALE format and prints all three parts. Costs a few cents.
cd "$(dirname "$0")"
python3 -u check_one.py 2>&1 | tee -a check_one.log
echo; echo "Done. Tell Claude. You can close this window."
