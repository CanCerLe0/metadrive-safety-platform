#!/usr/bin/env bash
# Start the local API, simulation worker, and web development server together.
set -euo pipefail

if [[ $# -ne 0 ]]; then
  echo "Usage: scripts/start-local.sh" >&2
  exit 2
fi

cd "$(dirname "$0")/.."
PROJECT_ROOT="$PWD"
API_PORT="${SAFETY_LOCAL_API_PORT:-8000}"
WEB_PORT="${SAFETY_LOCAL_WEB_PORT:-5173}"
export SAFETY_PLATFORM_VAR="${SAFETY_PLATFORM_VAR:-$PROJECT_ROOT/var}"
export UV_CACHE_DIR="${UV_CACHE_DIR:-$PROJECT_ROOT/.cache/uv}"
export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-$PROJECT_ROOT/.cache/uv/python}"
export MPLCONFIGDIR="${MPLCONFIGDIR:-$PROJECT_ROOT/.cache/matplotlib}"
export SAFETY_API_ORIGIN="http://127.0.0.1:$API_PORT"
LOG_DIR="$SAFETY_PLATFORM_VAR/logs"

for command in uv npm python3 curl; do
  if ! command -v "$command" >/dev/null 2>&1; then
    echo "Missing command: $command. See docs/部署说明.md for setup." >&2
    exit 1
  fi
done

LOCAL_API_PORT="$API_PORT" LOCAL_WEB_PORT="$WEB_PORT" python3 - <<'PY'
import os
import socket
import sys

try:
    ports = (int(os.environ["LOCAL_API_PORT"]), int(os.environ["LOCAL_WEB_PORT"]))
except ValueError:
    sys.exit("API and Web ports must be integers")
if ports[0] == ports[1] or any(not 1 <= port <= 65535 for port in ports):
    sys.exit("API and Web ports must differ and be between 1 and 65535")
for port in ports:
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", port))
        except OSError as exc:
            sys.exit(f"Local port {port} is unavailable: {exc}")
PY

mkdir -p "$SAFETY_PLATFORM_VAR" "$UV_CACHE_DIR" "$UV_PYTHON_INSTALL_DIR" "$MPLCONFIGDIR" "$LOG_DIR"
uv sync --dev --locked
if [[ ! -x web/node_modules/.bin/vite ]]; then
  npm --prefix web ci
fi

api_pid= worker_pid= web_pid=
cleanup() {
  trap - EXIT INT TERM
  for pid in "$web_pid" "$worker_pid" "$api_pid"; do
    if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; fi
  done
  for pid in "$web_pid" "$worker_pid" "$api_pid"; do
    if [[ -n "$pid" ]]; then wait "$pid" 2>/dev/null || true; fi
  done
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

"$PROJECT_ROOT/.venv/bin/safety-platform" serve --port "$API_PORT" >"$LOG_DIR/api.log" 2>&1 & api_pid=$!
"$PROJECT_ROOT/.venv/bin/safety-platform" worker >"$LOG_DIR/worker.log" 2>&1 & worker_pid=$!
(cd web && exec ./node_modules/.bin/vite --host 127.0.0.1 --port "$WEB_PORT" --strictPort) >"$LOG_DIR/web.log" 2>&1 & web_pid=$!

check_processes() {
  local name pid
  for name in api worker web; do
    case "$name" in
      api) pid="$api_pid" ;;
      worker) pid="$worker_pid" ;;
      web) pid="$web_pid" ;;
    esac
    if ! kill -0 "$pid" 2>/dev/null; then
      echo "$name exited. Recent log output:" >&2
      tail -n 30 "$LOG_DIR/$name.log" >&2
      exit 1
    fi
  done
}

echo "Starting API, worker, and web server..."
for ((attempt = 0; attempt < 120; attempt++)); do
  check_processes
  if curl -fsS --max-time 2 "http://127.0.0.1:$API_PORT/api/templates" >/dev/null 2>&1 \
    && curl -fsS --max-time 2 "http://127.0.0.1:$WEB_PORT/" >/dev/null 2>&1; then
    echo "Web: http://127.0.0.1:$WEB_PORT/"
    echo "API docs: http://127.0.0.1:$API_PORT/docs"
    echo "Logs: $LOG_DIR/"
    echo "Press Ctrl+C to stop all three services."
    while true; do
      check_processes
      sleep 1
    done
  fi
  sleep 0.5
done

echo "Services did not become ready. Inspect $LOG_DIR/" >&2
exit 1
