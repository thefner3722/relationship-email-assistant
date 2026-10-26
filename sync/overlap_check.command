#!/bin/bash
cd "$(dirname "$0")"
python3 -u overlap_check.py 2>&1 | tee overlap_check.log
echo; echo "Done. Tell Claude. You can close this window."
