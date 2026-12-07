#!/bin/bash
# Double-click to open the Job Agent dashboard (Mac)
cd "$(dirname "$0")"
[ -f .venv/bin/activate ] && source .venv/bin/activate
python3 ui.py
