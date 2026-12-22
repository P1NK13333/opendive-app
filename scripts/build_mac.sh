#!/bin/bash
# Build OpenDive.app and the .dmg on your own Mac (needs Python 3.12: brew install python@3.12).
set -euo pipefail
cd "$(dirname "$0")/.."
PY=$(command -v python3.12 || command -v python3)
[ -d .build-venv ] || "$PY" -m venv .build-venv
.build-venv/bin/pip install -q -r requirements.txt pyinstaller huggingface_hub
.build-venv/bin/python scripts/fetch_models.py
.build-venv/bin/python scripts/third_party_notices.py
.build-venv/bin/pyinstaller --noconfirm opendive.spec
PATH="$PWD/.build-venv/bin:$PATH" packaging/macos/make_dmg.sh
open dist
