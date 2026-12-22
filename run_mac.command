#!/bin/bash
# Double-click to run OpenDive on macOS (first run installs everything into .venv).
cd "$(dirname "$0")"
PY=$(command -v python3.12 || command -v python3.11 || command -v python3)
if [ ! -d .venv ]; then
  echo "Setting up (one time)..."
  "$PY" -m venv .venv || { echo "Install Python 3.11+ from python.org or 'brew install python@3.12'"; read; exit 1; }
  .venv/bin/pip install --upgrade pip >/dev/null
  .venv/bin/pip install -r requirements.txt || { echo "Install failed"; read; exit 1; }
fi
exec .venv/bin/python -m opendive
