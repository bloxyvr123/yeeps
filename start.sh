#!/usr/bin/env bash
# TrassEngine: start the Yeeps server on this PC (Linux / macOS).
#   ./start.sh            run the server (keep this window open)
#   ./start.sh --tunnel   also get a free https address for players anywhere
# The first run sets up Python packages and server/.env. For everything else
# (building the APK, the database, checks) run ./trassengine.sh.
set -e
cd "$(dirname "$0")/server"
PY=${PYTHON:-}
if [ -z "$PY" ]; then
  for c in python3 python; do
    if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then PY=$c; break; fi
  done
fi
[ -n "$PY" ] || { echo "Install Python 3.11 or newer (https://www.python.org/downloads/)"; exit 1; }
if [ ! -x .venv/bin/python ]; then
  echo "Setting up Python packages (first run, a few minutes)..."
  "$PY" -m venv .venv
fi
if ! .venv/bin/python -c "import fastapi, motor, uvicorn" 2>/dev/null; then
  .venv/bin/pip install --upgrade pip >/dev/null
  .venv/bin/pip install -r requirements.txt
fi
exec .venv/bin/python run.py "$@"
