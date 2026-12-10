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

export DING_HOST="${DING_HOST:-127.0.0.1}"
export DING_PORT="${DING_PORT:-8080}"

echo "[dingyuanying] Starting API backend on http://${DING_HOST}:${DING_PORT} ..."
(cd "$ROOT/services/chassis" && exec "$ROOT/.venv/bin/python" -m uvicorn app:app --host "$DING_HOST" --port "$DING_PORT" --reload) &
API_PID=$!
trap 'kill "$API_PID" 2>/dev/null || true' EXIT

echo "[dingyuanying] Starting Vite Web UI dev server on http://127.0.0.1:5173 ..."
cd "$ROOT/apps/web"
npm run dev
