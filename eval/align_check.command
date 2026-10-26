#!/bin/bash
# Checks that the prompts of the current setup are identical to the prompts of the 4.25 run (no model calls, only a few cheap embeddings). Takes about 1 minute.
cd "$(dirname "$0")"
python3 align_check.py 2>&1 | head -30
echo; echo "Done. Tell Claude the first line. You can close this window."
