#!/bin/bash
cd "$(dirname "$0")"
python3 live_check.py 2>&1 | tee live_check.log
echo; echo "Done. Tell Claude. You can close this window."; read -n 1
