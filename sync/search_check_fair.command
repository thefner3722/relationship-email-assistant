#!/bin/bash
cd "$(dirname "$0")"
python3 -u search_check.py --fair 2>&1 | tee search_check_fair.log
echo; echo "Done. Tell Claude. You can close this window."
