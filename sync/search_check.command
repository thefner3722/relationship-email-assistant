#!/bin/bash
cd "$(dirname "$0")"
python3 search_check.py 2>&1 | tee search_check.log
echo; echo "Done. Tell Claude. You can close this window."
