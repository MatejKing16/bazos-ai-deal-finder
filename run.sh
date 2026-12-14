#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

if [[ -x "$DIR/.venv/bin/python" ]]; then
  PYTHON_BIN="$DIR/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3)"
else
  echo "[run.sh] Python 3 nebyl nalezen v systému. Nainstalujte python3 a závislosti z requirements.txt." >&2
  exit 1
fi

export PYTHONUNBUFFERED=1
export PYTHONPATH="$DIR${PYTHONPATH:+:$PYTHONPATH}"

exec "$PYTHON_BIN" main.py "$@"
