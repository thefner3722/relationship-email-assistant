#!/bin/bash
cd "$(dirname "$0")"
python3 make_cases.py 6 2>&1 | tee make_cases.log
echo; echo "Done. Tell Claude. You can close this window."
