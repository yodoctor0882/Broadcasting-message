#!/bin/sh
cd "$(dirname "$0")"
[ -d venv ] || python3 -m venv venv
. venv/bin/activate
pip install -q -r requirements.txt
(sleep 2; open http://localhost:5000 2>/dev/null || xdg-open http://localhost:5000) &
python app.py
