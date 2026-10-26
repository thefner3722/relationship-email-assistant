#!/bin/bash
# The restore test: the M2 prompt (the email only), the M2 section order, no critic, the same 25 cases as the 4.25 run.
# Answers: is the critic what held the judge score up? Cost: about $7 (needs OpenAI credits). Stops by itself at $10.
cd "$(dirname "$0")"
python3 -u harness.py --system assistant --split dev --limit 25 --max-usd 10 --report-by bucket 2>&1 | tee -a harness_25.log
echo; echo "Done. Tell Claude. You can close this window."
