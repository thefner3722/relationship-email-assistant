#!/bin/bash
# Reruns two cases with the separate critic on and shows every change it makes. Costs a few cents.
cd "$(dirname "$0")"
python3 -u critic_edits_check.py 2>&1 | tee -a critic_edits_check.log
echo; echo "Done. Tell Claude. You can close this window."
