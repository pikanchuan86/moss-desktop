#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PY="${MOSS_PYTHON:-}"
if [[ -z "$PY" ]]; then
  for c in "$ROOT/.venv/bin/python" "$HOME/.local/bin/python3.11" python3.11 python3; do
    if command -v "$c" >/dev/null 2>&1 || [[ -x "$c" ]]; then
      PY="$c"
      break
    fi
  done
fi

if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
  "$PY" -m venv "$ROOT/.venv"
  "$ROOT/.venv/bin/pip" install -r "$ROOT/services/chassis/requirements.txt"
fi

cd "$ROOT/apps/desktop"
if [[ ! -d node_modules ]]; then
  npm install
fi
npm run dev
