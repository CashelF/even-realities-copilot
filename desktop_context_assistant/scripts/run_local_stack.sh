#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$APP_DIR/.." && pwd)"

: "${CONDA_ENV:=context-assistant}"

if [[ "${CONTEXT_ASSISTANT_SKIP_CONDA:-0}" != "1" \
  && "${CONTEXT_ASSISTANT_STACK_IN_CONDA:-0}" != "1" \
  && "${CONDA_DEFAULT_ENV:-}" != "$CONDA_ENV" \
  && -z "${VIRTUAL_ENV:-}" \
  && "$(command -v conda || true)" != "" ]]; then
  export CONTEXT_ASSISTANT_STACK_IN_CONDA=1
  exec conda run --no-capture-output -n "$CONDA_ENV" "$0" "$@"
fi

load_env_file() {
  local env_file="$1"
  local line key value
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    [[ -z "$line" || "$line" =~ ^[[:space:]]*# ]] && continue
    if [[ "$line" =~ ^[[:space:]]*([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
      key="${BASH_REMATCH[1]}"
      value="${BASH_REMATCH[2]}"
      if [[ -z "${!key+x}" ]]; then
        if [[ "$value" == \"*\" && "$value" == *\" ]]; then
          value="${value:1:${#value}-2}"
        elif [[ "$value" == \'*\' && "$value" == *\' ]]; then
          value="${value:1:${#value}-2}"
        fi
        export "$key=$value"
      fi
    fi
  done < "$env_file"
}

if [[ -f "$APP_DIR/.env" ]]; then
  load_env_file "$APP_DIR/.env"
fi

: "${CONTEXT_ASSISTANT_HOST:=0.0.0.0}"
: "${CONTEXT_ASSISTANT_PORT:=8765}"
: "${CONTEXT_ASSISTANT_AUTH_TOKEN:=change-me}"
: "${DEEP_PROVIDER:=local}"
: "${DEEP_HOST:=127.0.0.1}"
: "${DEEP_PORT:=8081}"
: "${DEEP_BASE_URL:=http://${DEEP_HOST}:${DEEP_PORT}/v1}"
if [[ -z "${START_DEEP_MODEL+x}" ]]; then
  if [[ "$DEEP_PROVIDER" == "deepseek" ]]; then
    START_DEEP_MODEL=false
  else
    START_DEEP_MODEL=true
  fi
fi
: "${STT_ENABLED:=true}"

if [[ -z "${LLAMA_SERVER:-}" ]]; then
  if [[ -x "$REPO_ROOT/third_party/llama.cpp/build-cuda/bin/llama-server" ]]; then
    export LLAMA_SERVER="$REPO_ROOT/third_party/llama.cpp/build-cuda/bin/llama-server"
  else
    export LLAMA_SERVER="llama-server"
  fi
fi

if [[ -z "${DEEP_MODEL_PATH:-}" \
  && -f "$REPO_ROOT/models/Qwen3.6-35B-A3B-Q4_K_M.gguf" ]]; then
  export DEEP_MODEL_PATH="$REPO_ROOT/models/Qwen3.6-35B-A3B-Q4_K_M.gguf"
fi

if [[ "$CONTEXT_ASSISTANT_AUTH_TOKEN" == "change-me" || -z "$CONTEXT_ASSISTANT_AUTH_TOKEN" ]]; then
  echo "warning: CONTEXT_ASSISTANT_AUTH_TOKEN is still the default; set a real token before using this beyond local testing" >&2
fi

if ! python -c "import fastapi, uvicorn" >/dev/null 2>&1; then
  echo "backend dependencies are missing; run: pip install -e \".[dev]\" from $APP_DIR" >&2
  exit 1
fi

if [[ "$STT_ENABLED" == "true" ]] && ! python -c "import faster_whisper, multipart" >/dev/null 2>&1; then
  echo "local STT dependencies are missing; run: pip install -e \".[dev,stt]\" from $APP_DIR" >&2
  exit 1
fi

if [[ "$START_DEEP_MODEL" == "true" ]]; then
  if [[ "$LLAMA_SERVER" != "llama-server" && ! -x "$LLAMA_SERVER" ]]; then
    echo "LLAMA_SERVER does not exist or is not executable: $LLAMA_SERVER" >&2
    exit 1
  fi
  if [[ -n "${DEEP_MODEL_PATH:-}" && ! -f "$DEEP_MODEL_PATH" ]]; then
    echo "DEEP_MODEL_PATH does not exist: $DEEP_MODEL_PATH" >&2
    exit 1
  fi
fi

http_ok() {
  local url="$1"
  shift || true
  curl -fsS "$@" "$url" >/dev/null 2>&1
}

wait_for_http() {
  local label="$1"
  local url="$2"
  local timeout_seconds="$3"
  shift 3
  local deadline=$((SECONDS + timeout_seconds))
  while (( SECONDS < deadline )); do
    if http_ok "$url" "$@"; then
      echo "$label is ready"
      return 0
    fi
    sleep 1
  done
  echo "timed out waiting for $label at $url" >&2
  return 1
}

DEEP_PID=""
BACKEND_PID=""

cleanup() {
  local code=$?
  trap - EXIT INT TERM
  if [[ -n "$BACKEND_PID" ]] && kill -0 "$BACKEND_PID" >/dev/null 2>&1; then
    kill "$BACKEND_PID" >/dev/null 2>&1 || true
    wait "$BACKEND_PID" >/dev/null 2>&1 || true
  fi
  if [[ -n "$DEEP_PID" ]] && kill -0 "$DEEP_PID" >/dev/null 2>&1; then
    kill "$DEEP_PID" >/dev/null 2>&1 || true
    wait "$DEEP_PID" >/dev/null 2>&1 || true
  fi
  exit "$code"
}
trap cleanup EXIT INT TERM

DEEP_BASE_URL_STRIPPED="${DEEP_BASE_URL%/}"
DEEP_HEALTH_URL="${DEEP_BASE_URL_STRIPPED%/v1}/health"
BACKEND_HEALTH_URL="http://127.0.0.1:${CONTEXT_ASSISTANT_PORT}/health"

if [[ "$START_DEEP_MODEL" == "true" ]]; then
  if http_ok "$DEEP_HEALTH_URL"; then
    echo "using existing deep model endpoint at $DEEP_HEALTH_URL"
  else
    echo "starting deep model endpoint with $LLAMA_SERVER"
    "$SCRIPT_DIR/run_deep_model.sh" &
    DEEP_PID=$!
    sleep 1
    if ! kill -0 "$DEEP_PID" >/dev/null 2>&1; then
      wait "$DEEP_PID"
    fi
    wait_for_http "deep model endpoint" "$DEEP_HEALTH_URL" 240
  fi
else
  echo "START_DEEP_MODEL=false; expecting deep endpoint at $DEEP_BASE_URL"
fi

if http_ok "$BACKEND_HEALTH_URL" -H "Authorization: Bearer ${CONTEXT_ASSISTANT_AUTH_TOKEN}"; then
  echo "using existing backend at $BACKEND_HEALTH_URL"
else
  echo "starting FastAPI backend on ${CONTEXT_ASSISTANT_HOST}:${CONTEXT_ASSISTANT_PORT}"
  (
    cd "$APP_DIR"
    python -m uvicorn app.main:app \
      --host "$CONTEXT_ASSISTANT_HOST" \
      --port "$CONTEXT_ASSISTANT_PORT"
  ) &
  BACKEND_PID=$!
  sleep 1
  if ! kill -0 "$BACKEND_PID" >/dev/null 2>&1; then
    wait "$BACKEND_PID"
  fi
  wait_for_http "backend" "$BACKEND_HEALTH_URL" 30 -H "Authorization: Bearer ${CONTEXT_ASSISTANT_AUTH_TOKEN}"
fi

cat <<EOF

Context assistant stack is running.

Local backend:
  http://127.0.0.1:${CONTEXT_ASSISTANT_PORT}

Phone backend URL over Tailscale:
  http://<desktop-tailnet-name>:${CONTEXT_ASSISTANT_PORT}
  or http://<desktop-tailscale-ip>:${CONTEXT_ASSISTANT_PORT}

Bearer token:
  configured from desktop_context_assistant/.env

Press Ctrl-C to stop processes started by this script.
EOF

PIDS=()
if [[ -n "$DEEP_PID" ]]; then
  PIDS+=("$DEEP_PID")
fi
if [[ -n "$BACKEND_PID" ]]; then
  PIDS+=("$BACKEND_PID")
fi

if (( ${#PIDS[@]} == 0 )); then
  while true; do
    sleep 3600
  done
fi

wait -n "${PIDS[@]}"
