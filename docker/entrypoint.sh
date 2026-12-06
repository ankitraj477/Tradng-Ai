#!/usr/bin/env sh
set -eu

# Run exactly one autonomous TradingEngine daemon (protected by SingleInstanceLock)
python -m app.engine --live &
ENGINE_PID=$!

cleanup() {
    kill "$ENGINE_PID" 2>/dev/null || true
}
trap cleanup INT TERM

# Serve Flask dashboard via multi-worker Gunicorn WSGI without spawning extra engines
exec gunicorn -w 2 --threads 4 -b "${APP_HOST:-0.0.0.0}:${APP_PORT:-5000}" "app.dashboard:get_app()"
