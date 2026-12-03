#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")/.."
export UV_CACHE_DIR="${UV_CACHE_DIR:-runtime/uv-cache}"
mkdir -p runtime/test-temp
export TMPDIR="$PWD/runtime/test-temp"
export TEMP="$TMPDIR" TMP="$TMPDIR"
uv sync --locked --python 3.12
exec uv run --no-sync python -m pytest "$@"
