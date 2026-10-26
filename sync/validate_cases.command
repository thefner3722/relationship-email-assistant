#!/bin/bash
cd "$(dirname "$0")"
python3 validate_cases.py 2>&1 | tee validate_cases.log
echo; echo "Done. Tell Claude. You can close this window."
