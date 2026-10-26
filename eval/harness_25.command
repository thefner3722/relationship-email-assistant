#!/bin/bash
# FINAL ablation on the 25 dev cases: today's search (assistant) vs re-rank 100 (assistant_rerank).
# Both arms use the final setup: no separate critic call (the check is in the prompt), cache-friendly context order.
# Each arm stops by itself at $10. Results are saved case by case. Add OpenAI credits first (about $14 needed).
cd "$(dirname "$0")"
for S in assistant assistant_rerank; do
  python3 -u harness.py --system $S --split dev --limit 25 --max-usd 10 --report-by bucket 2>&1 | tee -a harness_25.log
done
echo; echo "Done. Tell Claude. You can close this window."
