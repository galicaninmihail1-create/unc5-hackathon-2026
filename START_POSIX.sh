#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then "${PYTHON:-python3.12}" -m venv .venv; fi
.venv/bin/python -m pip install --disable-pip-version-check -r backend/requirements.txt
exec .venv/bin/python scripts/serve_r11.py

