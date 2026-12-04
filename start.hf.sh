#!/bin/sh
set -e

export STORAGE_PATH="${STORAGE_PATH:-/tmp/storage/uploads}"
export OLLAMA_MODELS="${OLLAMA_MODELS:-/tmp/ollama_models}"
export OLLAMA_HOST="${OLLAMA_HOST:-http://127.0.0.1:11434}"
export OLLAMA_MODEL="${OLLAMA_MODEL:-mindmap-model}"
export OLLAMA_TIMEOUT="${OLLAMA_TIMEOUT:-180}"
export AI_STEP1_PROVIDER="${AI_STEP1_PROVIDER:-ollama}"
export AI_STEP2_PROVIDER="${AI_STEP2_PROVIDER:-ollama}"
export AI_TIMEOUT="${AI_TIMEOUT:-240}"

mkdir -p "$STORAGE_PATH" "$OLLAMA_MODELS" /tmp/nginx_client_body /tmp/nginx_proxy /tmp/nginx_fastcgi /tmp/nginx_uwsgi /tmp/nginx_scgi

if [ -n "${SPACE_HOST:-}" ]; then
  if [ -z "${CORS_ORIGINS:-}" ]; then
    export CORS_ORIGINS="[\"https://${SPACE_HOST}\"]"
  fi
  if [ -z "${AUTH_COOKIE_SECURE:-}" ]; then
    export AUTH_COOKIE_SECURE="true"
  fi
fi

echo "Starting Ollama server..."
ollama serve &
OLLAMA_PID=$!

(
  until ollama list >/dev/null 2>&1; do sleep 1; done
  if ! ollama list | grep -q "${OLLAMA_MODEL}"; then
    echo "Creating ${OLLAMA_MODEL} from /app/AI/Modelfile..."
    ollama create "${OLLAMA_MODEL}" -f /app/AI/Modelfile || true
  fi
) &

cd /app/backend
echo "Running database migrations..."
alembic upgrade head

echo "Starting background worker..."
python -m app.worker &
WORKER_PID=$!

echo "Starting FastAPI backend on 127.0.0.1:8000..."
uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1 &
BACKEND_PID=$!

echo "Starting Next.js frontend on 127.0.0.1:3000..."
PORT=3000 HOSTNAME=127.0.0.1 node /app/frontend/server.js &
FRONTEND_PID=$!

trap 'kill "$OLLAMA_PID" "$WORKER_PID" "$BACKEND_PID" "$FRONTEND_PID" 2>/dev/null || true' EXIT INT TERM

echo "Starting Nginx on port 7860..."
exec nginx -g "daemon off;"
