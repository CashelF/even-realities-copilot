#!/usr/bin/env bash
set -euo pipefail

: "${LLAMA_SERVER:=llama-server}"
: "${DEEP_HOST:=127.0.0.1}"
: "${DEEP_PORT:=8081}"
: "${DEEP_HF_REPO:=lmstudio-community/Qwen3.6-35B-A3B-GGUF:Q4_K_M}"
: "${DEEP_HF_FILE:=Qwen3.6-35B-A3B-Q4_K_M.gguf}"
: "${DEEP_MODEL_PATH:=}"
: "${DEEP_MODEL_ALIAS:=Qwen3.6-35B-A3B}"
: "${DEEP_CTX_SIZE:=2048}"
: "${DEEP_N_GPU_LAYERS:=auto}"
: "${DEEP_PARALLEL:=1}"
: "${DEEP_REASONING:=off}"

# GTX 1080 8GB cannot hold this model fully in VRAM. `auto` plus one server
# slot let llama.cpp fit the best layer split observed on this machine.
# Avoid --cpu-moe here unless benchmarking; it lowered VRAM use but made prompt
# prefill much slower for this workload.
read -r -a EXTRA_ARGS <<< "${DEEP_EXTRA_ARGS:-}"

MODEL_ARGS=()
if [[ -n "$DEEP_MODEL_PATH" ]]; then
  MODEL_ARGS=(-m "$DEEP_MODEL_PATH")
else
  MODEL_ARGS=(-hf "$DEEP_HF_REPO" --hf-file "$DEEP_HF_FILE" --no-mmproj)
fi

exec "$LLAMA_SERVER" \
  "${MODEL_ARGS[@]}" \
  --alias "$DEEP_MODEL_ALIAS" \
  --host "$DEEP_HOST" \
  --port "$DEEP_PORT" \
  --reasoning "$DEEP_REASONING" \
  --ctx-size "$DEEP_CTX_SIZE" \
  --parallel "$DEEP_PARALLEL" \
  --no-ui \
  -ngl "$DEEP_N_GPU_LAYERS" \
  -ctk q4_0 \
  -ctv q4_0 \
  "${EXTRA_ARGS[@]}"
