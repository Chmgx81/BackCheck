#!/usr/bin/env bash
# Launcher for the Fly.io Sprite `http` service on port 8080.
#
# Layout expected under $BACKCHECK_SPRITE_ROOT (default /home/sprite/backcheck-release):
#   app/ profiles/ .venv/ .env   FastAPI backend
#   frontend/server.js           Next.js standalone build (server.js, .next, public, node_modules)
#   data/                        SQLite state and logs
#
# The API listens on loopback only; the Next.js server is the public listener
# and adds the service token server-side when proxying /api/*.
set -euo pipefail

ROOT="${BACKCHECK_SPRITE_ROOT:-/home/sprite/backcheck-release}"
cd "$ROOT"

if [[ ! -f "$ROOT/.env" ]]; then
  echo "BackCheck launcher: missing $ROOT/.env" >&2
  exit 1
fi

export PATH="/usr/local/share/mise/shims:/usr/local/share/mise/installs/node/26/bin:$PATH"
set -a
# shellcheck disable=SC1091
source "$ROOT/.env"
set +a

BACKEND_HOST="127.0.0.1"
BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${PORT:-8080}"

mkdir -p "$ROOT/data/logs"
LOG_DIR="$ROOT/data/logs"

"$ROOT/.venv/bin/uvicorn" app.main:app --host "$BACKEND_HOST" --port "$BACKEND_PORT" \
  >>"$LOG_DIR/api.log" 2>&1 &
API_PID=$!

WEB_PID=""
cleanup() {
  if [[ -n "$WEB_PID" ]]; then kill "$WEB_PID" 2>/dev/null || true; fi
  kill "$API_PID" 2>/dev/null || true
  wait "$API_PID" 2>/dev/null || true
}
trap cleanup EXIT TERM INT

for _ in $(seq 1 60); do
  if curl -fsS "http://$BACKEND_HOST:$BACKEND_PORT/health" >/dev/null 2>&1; then
    break
  fi
  if ! kill -0 "$API_PID" 2>/dev/null; then
    echo "BackCheck launcher: API exited during startup" >&2
    tail -n 40 "$LOG_DIR/api.log" >&2 || true
    exit 1
  fi
  sleep 0.5
done
if ! curl -fsS "http://$BACKEND_HOST:$BACKEND_PORT/health" >/dev/null 2>&1; then
  echo "BackCheck launcher: API did not become healthy" >&2
  tail -n 40 "$LOG_DIR/api.log" >&2 || true
  exit 1
fi

export BACKCHECK_API_URL="http://$BACKEND_HOST:$BACKEND_PORT"
export BACKCHECK_PROXY_AUTH="true"
export PORT="$FRONTEND_PORT"
export HOSTNAME="0.0.0.0"

node "$ROOT/frontend/server.js" >>"$LOG_DIR/web.log" 2>&1 &
WEB_PID=$!
wait "$WEB_PID"
