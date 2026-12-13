#!/usr/bin/env bash
# Starts StyleMatch Lite on http://localhost:8765 (or PORT from the environment / .env).
#   ./run.sh          live mode: Claude (Claude Code login or ANTHROPIC_API_KEY) + the model libraries
#   ./run.sh --demo   demo mode: recorded search results and bundled characters; only Blender is needed
# If a StyleMatch Lite server from this folder is already running (e.g. an earlier ./run.sh), it's stopped first.
set -e
cd "$(dirname "$0")"

ARGS=()
for a in "$@"; do
  case "$a" in
    --demo) ARGS+=("--demo") ;;
    -h|--help) sed -n '2,5p' "$0"; exit 0 ;;
    *) echo "Unknown option: $a (use --demo or nothing)"; exit 2 ;;
  esac
done

if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
fi
.venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt

if [ -z "${PORT:-}" ] && [ -f .env ]; then
  PORT=$(sed -n 's/^PORT=//p' .env | tail -1)
fi
PORT="${PORT:-8765}"

pid=$(lsof -t -iTCP:"$PORT" -sTCP:LISTEN 2>/dev/null | head -1 || true)
if [ -n "$pid" ]; then
  cwd=$(lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')
  if ps -o command= -p "$pid" | grep -q "server.py" && [ "$cwd" = "$PWD" ]; then
    echo "Stopping the StyleMatch Lite server that's already running (pid $pid)…"
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 40); do kill -0 "$pid" 2>/dev/null || break; sleep 0.25; done
    kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null || true
  else
    for p in $(seq $((PORT + 1)) $((PORT + 20))); do
      if ! lsof -iTCP:"$p" -sTCP:LISTEN >/dev/null 2>&1; then
        echo "Port $PORT is used by another program; using port $p instead."
        PORT=$p
        break
      fi
    done
  fi
fi

export PORT
exec .venv/bin/python server.py ${ARGS[@]+"${ARGS[@]}"}
