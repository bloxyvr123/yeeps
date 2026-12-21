#!/usr/bin/env bash
# TrassEngine: set up your Yeeps server and build your APK (Linux / macOS).
set -e
cd "$(dirname "$0")"
PY=${PYTHON:-}
if [ -z "$PY" ]; then
  for c in python3 python; do
    if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then PY=$c; break; fi
  done
fi
[ -n "$PY" ] || { echo "TrassEngine needs Python 3.11 or newer (https://www.python.org/downloads/)"; exit 1; }
[ -x server/.venv/bin/python ] || { echo "Setting up Python packages (first run, a few minutes)..."; "$PY" -m venv server/.venv; }
if ! server/.venv/bin/python -c "import fastapi, motor, UnityPy, keystone, capstone" 2>/dev/null; then
  server/.venv/bin/pip install --upgrade pip >/dev/null
  server/.venv/bin/pip install -r server/requirements.txt -r tools/requirements-buddy-apk.txt
fi
exec server/.venv/bin/python tools/wizard.py
