#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
  bash "$ROOT/scripts/setup-chassis.sh"
fi

if [[ ! -d "$ROOT/apps/web/node_modules" ]]; then
  npm --prefix "$ROOT/apps/web" install --no-audit --no-fund
fi

export TROUT_HOST="${TROUT_HOST:-127.0.0.1}"
export TROUT_PORT="${TROUT_PORT:-8080}"

echo "[trout] Starting API backend on http://${TROUT_HOST}:${TROUT_PORT} ..."
(cd "$ROOT/services/chassis" && exec "$ROOT/.venv/bin/python" -m uvicorn app:app --host "$TROUT_HOST" --port "$TROUT_PORT" --reload) &
API_PID=$!
trap 'kill "$API_PID" 2>/dev/null || true' EXIT

echo "[trout] Starting Vite Web UI dev server on http://127.0.0.1:5173 ..."
cd "$ROOT/apps/web"
npm run dev
