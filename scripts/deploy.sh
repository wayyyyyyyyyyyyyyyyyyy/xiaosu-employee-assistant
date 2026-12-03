#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")/.."
if [ "${1:-}" = "--docker" ]; then
  exec docker compose -f deploy/docker-compose.yml up --build -d
fi
: "${ADMIN_PASSWORD:?请先设置 ADMIN_PASSWORD 再对外网部署}"
export HOST="${HOST:-0.0.0.0}"
exec bash scripts/start.sh
