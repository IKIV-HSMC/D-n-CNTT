#!/bin/sh
set -e

export STORAGE_PATH="${STORAGE_PATH:-/tmp/storage/uploads}"
mkdir -p "$STORAGE_PATH"

echo "Running database migrations..."
alembic upgrade head

echo "Starting background worker..."
python -m app.worker &
WORKER_PID=$!

trap 'kill "$WORKER_PID" 2>/dev/null || true' EXIT INT TERM

echo "Starting FastAPI backend on port ${PORT:-8000}..."
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
