#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PY="${TROUT_PYTHON:-}"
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

if [[ ! -f "$ROOT/apps/web/dist/index.html" ]]; then
  echo "[trout] Building responsive Web SPA..."
  if [[ ! -d "$ROOT/apps/web/node_modules" ]]; then
    npm --prefix "$ROOT/apps/web" install --no-audit --no-fund
  fi
  npm --prefix "$ROOT/apps/web" run build
fi

export TROUT_HOST="${TROUT_HOST:-0.0.0.0}"
export TROUT_PORT="${TROUT_PORT:-8080}"
echo "[trout] Starting Cloud Agent on http://${TROUT_HOST}:${TROUT_PORT}"
cd "$ROOT/services/chassis"
exec "$ROOT/.venv/bin/python" -m uvicorn app:app --host "$TROUT_HOST" --port "$TROUT_PORT"
