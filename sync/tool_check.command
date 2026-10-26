#!/bin/bash
cd "$(dirname "$0")"
python3 -u tool_check.py --max-usd 6 2>&1 | tee tool_check.log
echo; echo "Done. Tell Claude. You can close this window."
