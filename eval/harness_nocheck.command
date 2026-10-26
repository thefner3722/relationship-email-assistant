#!/bin/bash
# Extra comparison: the same 25 cases, same setup as `assistant`, but the prompt has NO checklist (email, then rationale).
# Answers: is the checklist what lowered the judge score? Cost: about $7 (needs OpenAI credits). Stops by itself at $10.
cd "$(dirname "$0")"
python3 -u harness.py --system assistant_nocheck --split dev --limit 25 --max-usd 10 --report-by bucket 2>&1 | tee -a harness_25.log
echo; echo "Done. Tell Claude. You can close this window."
