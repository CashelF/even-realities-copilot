# Desktop Context Assistant

Local FastAPI backend for a private smart-glasses context assistant.

The phone streams transcript chunks over Tailscale. In live glasses-mic mode,
the phone can also upload cheap on-device VAD-filtered audio chunks; this
backend can transcribe them locally with faster-whisper on CPU/GPU, send the
same audio chunks to a hosted transcription endpoint, or send the audio
directly to OpenAI Realtime 2.0 for one audio-in/text-out decision. The service
keeps a short raw in-memory transcript buffer and runs a warm local or hosted
deep model on a periodic transcript window when using transcript-based modes.
The model returns one JSON decision containing whether to push a brief factual
answer or correction to the glasses.

There is no built-in memory layer now. Prior-context memory and web search can
be added later as external context providers.

## Setup

```bash
cd desktop_context_assistant
conda create -n context-assistant python=3.12
conda activate context-assistant
pip install -e ".[dev,stt]"
cp .env.example .env
```

Set `CONTEXT_ASSISTANT_AUTH_TOKEN` to a long random value and use the same
token in the phone app.

## Deep Model Provider

By default the evaluator uses the local llama.cpp endpoint:

```env
DEEP_PROVIDER=local
DEEP_BASE_URL=http://127.0.0.1:8081/v1
DEEP_MODEL=Qwen3.6-35B-A3B
```

You can switch the same backend to DeepSeek V4 Flash without putting the API
key on the phone. Add the key to this file:

```bash
desktop_context_assistant/.env
```

```env
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-v4-flash
DEEPSEEK_API_KEY=your-key-here
```

Set `DEEP_PROVIDER=deepseek` before startup, or use the Context Scout settings
screen in the Android app to switch between Local and DeepSeek while the backend
is running. The app only sends the provider choice; the desktop keeps the API
key and makes the model request.

## Local Speech To Text

The STT path defaults to CPU-only faster-whisper:

```env
STT_ENABLED=true
STT_PROVIDER=local
STT_MODEL_SIZE=small.en
STT_DEVICE=cpu
STT_COMPUTE_TYPE=int8
STT_MODEL_DIR=./models/whisper
STT_LANGUAGE=en
STT_BEAM_SIZE=5
```

The first audio upload lazily downloads and loads the model. You can prewarm it
with any audio file:

```bash
conda run --no-capture-output -n context-assistant python -c \
  "from faster_whisper import WhisperModel; WhisperModel('small.en', device='cpu', compute_type='int8', download_root='models/whisper')"
```

On the current desktop, `small.en` loaded in about 21s on first run and
transcribed a 17.4s MP3 in about 3.9s on CPU. If accuracy is not good enough,
try `STT_MODEL_SIZE=medium.en` or `large-v3-turbo`; if latency becomes too high,
move STT to GPU by reducing the LLM GPU offload first.

For the GTX 1080 setup, the faster local test option is:

```env
STT_PROVIDER=local
STT_MODEL_SIZE=large-v3-turbo
STT_DEVICE=cuda
STT_COMPUTE_TYPE=int8
```

The Context Scout settings screen can switch the backend STT model/device at
runtime. The backend reloads the STT service after a change; the first audio
chunk after switching pays the model load cost.

## Hosted Speech To Text

To compare the same phone/glasses audio against hosted transcription, switch
only the backend `.env`. The phone still uploads audio to the desktop over
Tailscale; the desktop makes the hosted STT request.

```env
STT_PROVIDER=openai
STT_HOSTED_BASE_URL=https://api.openai.com/v1
STT_HOSTED_MODEL=gpt-4o-mini-transcribe
STT_HOSTED_API_KEY=your-openai-key-here
STT_HOSTED_TIMEOUT_SECONDS=20
STT_FALLBACK_TO_LOCAL=false
```

`STT_HOSTED_PROMPT` is optional. Use it for domain hints such as names,
acronyms, or project terms that the mic path commonly garbles:

```env
STT_HOSTED_PROMPT=Cashel may ask about LoRA, GRPO, Qwen, DeepSeek, Even G1, Tailscale, and Flutter.
```

Restart `./scripts/run_local_stack.sh` after changing STT env values. The
state endpoint reports the active audio/STT mode under `model_health.stt`.

## OpenAI Realtime 2.0 Audio Decisions

For audio-in/text-out evaluation, use OpenAI Realtime 2.0. The phone still only
talks to the desktop over Tailscale. The desktop keeps the Realtime WebSocket
open, converts incoming WAV chunks to 24 kHz mono PCM16, and sends each
VAD-confirmed speech chunk directly to `gpt-realtime-2`. This bypasses separate
STT and bypasses the local/DeepSeek deep evaluator for that audio chunk.

```env
STT_PROVIDER=openai_realtime
OPENAI_REALTIME_BASE_URL=wss://api.openai.com/v1/realtime
OPENAI_REALTIME_MODEL=gpt-realtime-2
OPENAI_REALTIME_API_KEY=your-openai-key-here
OPENAI_REALTIME_TIMEOUT_SECONDS=20
OPENAI_REALTIME_MAX_TOKENS=180
OPENAI_REALTIME_TEMPERATURE=0.2
OPENAI_REALTIME_REASONING_EFFORT=low
```

If `OPENAI_REALTIME_API_KEY` is blank, the backend falls back to
`OPENAI_API_KEY`, so you can keep one OpenAI key in `.env`. The Android app can
switch between Local Whisper and OpenAI Realtime 2.0 from Context Scout
settings, but the key stays on the desktop.

The phone applies a cheap RMS/frame speech gate before upload, including the
phone-mic fallback path. Silent chunks are dropped locally so Realtime does not
burn tokens on empty audio.

## One-Command Local Stack

The normal local entry point starts both the deep model endpoint and the FastAPI
backend, waits for health checks, and stops both when you press Ctrl-C:

```bash
./scripts/run_local_stack.sh
```

The script automatically uses the `context-assistant` conda env when available.
It also prefers the local CUDA llama.cpp build and local model file if they
exist:

- `../third_party/llama.cpp/build-cuda/bin/llama-server`
- `../models/Qwen3.6-35B-A3B-Q4_K_M.gguf`

Useful overrides:

```bash
CONDA_ENV=context-assistant ./scripts/run_local_stack.sh
CONTEXT_ASSISTANT_SKIP_CONDA=1 ./scripts/run_local_stack.sh
LLAMA_SERVER=/path/to/llama-server ./scripts/run_local_stack.sh
DEEP_MODEL_PATH=/path/to/Qwen3.6-35B-A3B-Q4_K_M.gguf ./scripts/run_local_stack.sh
START_DEEP_MODEL=false ./scripts/run_local_stack.sh
```

The script reads simple `.env` `KEY=value` lines without overriding variables
you pass on the command line. If `.env` has `DEEP_PROVIDER=deepseek`, the
script skips starting the local llama.cpp model unless you explicitly set
`START_DEEP_MODEL=true`.

## Manual Model Server

Install llama.cpp separately, then start the OpenAI-compatible deep endpoint:

```bash
./scripts/run_deep_model.sh
```

If `llama-server` is not on `PATH`, point the scripts at a local build:

```bash
LLAMA_SERVER=/path/to/llama-server ./scripts/run_deep_model.sh
```

For this WSL machine, CUDA is installed inside the conda environment and
llama.cpp is built with `CMAKE_CUDA_ARCHITECTURES=61` for the GTX 1080:

```bash
mamba install -n context-assistant -c conda-forge cuda-toolkit=12.6
conda run -n context-assistant bash -lc \
  'cmake -S ../third_party/llama.cpp -B ../third_party/llama.cpp/build-cuda \
    -DGGML_CUDA=ON \
    -DCMAKE_CUDA_ARCHITECTURES=61 \
    -DCMAKE_CUDA_COMPILER=$CONDA_PREFIX/bin/nvcc \
    -DCUDAToolkit_ROOT=$CONDA_PREFIX \
    -DCMAKE_C_COMPILER=$CONDA_PREFIX/bin/x86_64-conda-linux-gnu-cc \
    -DCMAKE_CXX_COMPILER=$CONDA_PREFIX/bin/x86_64-conda-linux-gnu-c++ \
    -DLLAMA_BUILD_SERVER=ON \
    -DCMAKE_BUILD_TYPE=Release'
conda run -n context-assistant bash -lc \
  'cmake --build ../third_party/llama.cpp/build-cuda --target llama-server -j$(nproc)'
```

For a locally downloaded deep GGUF, bypass Hugging Face auto-downloads:

```bash
LLAMA_SERVER=../third_party/llama.cpp/build-cuda/bin/llama-server \
DEEP_MODEL_PATH=/path/to/Qwen3.6-35B-A3B-Q4_K_M.gguf \
DEEP_CTX_SIZE=2048 \
DEEP_N_GPU_LAYERS=auto \
./scripts/run_deep_model.sh
```

The Qwen3 runner defaults to `--reasoning off` so JSON responses are returned
in the OpenAI-compatible `message.content` field. The backend no longer uses a
small gate model in the hot path. It evaluates with the deep model every
`DEEP_EVALUATION_INTERVAL_SECONDS` while new speech is arriving, or after
`DEEP_SILENCE_EVALUATION_SECONDS` of quiet. It never overlaps deep calls; new
speech that arrives while the model is busy is folded into the next evaluation.
Obvious filler/noise transcripts such as "mm-hmm" and common silence
hallucinations are filtered before the deep provider, but factual statements and
questions still go through the model.

On the GTX 1080 WSL test machine, the best measured deep runner settings were
`DEEP_CTX_SIZE=2048`, `DEEP_N_GPU_LAYERS=auto`, `DEEP_PARALLEL=1`, quantized KV
cache, and `--no-ui`. A realistic evaluator call took about 7s cold and about
4s after prompt-cache reuse. `--cpu-moe` used less VRAM but was slower for this
prompt shape.

The model scripts are intentionally editable. The backend only depends on the
OpenAI-compatible HTTP API and does not start, stop, unload, or hot-swap models.

## Manual Backend

```bash
uvicorn app.main:app --host "${CONTEXT_ASSISTANT_HOST:-0.0.0.0}" --port "${CONTEXT_ASSISTANT_PORT:-8765}"
```

Prefer binding to your Tailscale interface/IP. If binding to `0.0.0.0`, keep a
firewall rule that only allows your tailnet and never expose this port to the
public internet. Do not use Tailscale Funnel for this service.

Phone URL examples:

- `http://desktop-name:8765`
- `http://100.x.y.z:8765`

## Smoke Test

With the backend running:

```bash
python scripts/dev_fake_phone_client.py \
  --base-url http://127.0.0.1:8765 \
  --token "$CONTEXT_ASSISTANT_AUTH_TOKEN"
```

Or post one chunk:

```bash
python scripts/dev_send_transcript.py \
  --base-url http://127.0.0.1:8765 \
  --token "$CONTEXT_ASSISTANT_AUTH_TOKEN" \
  --text "Glasses, what is the capital of Croatia?"
```

Correction check:

```bash
python scripts/dev_send_transcript.py \
  --base-url http://127.0.0.1:8765 \
  --token "$CONTEXT_ASSISTANT_AUTH_TOKEN" \
  --text "I think there are 356 days in a year."
```

Audio upload/STT check:

```bash
python scripts/dev_send_audio.py \
  --base-url http://127.0.0.1:8765 \
  --token "$CONTEXT_ASSISTANT_AUTH_TOKEN" \
  --audio ../third_party/llama.cpp/tools/mtmd/test-2.mp3
```

## Useful Endpoints

- `GET /health`
- `POST /api/v1/transcript/chunk`
- `POST /api/v1/transcript/audio`
- `WS /api/v1/transcript/stream`
- `WS /api/v1/phone/events?device_id=phone-g1-main`
- `GET /api/v1/pushes/next?device_id=phone-g1-main&timeout_seconds=25`
- `GET /api/v1/config/deep-model`
- `POST /api/v1/config/deep-model`
- `GET /api/v1/config/stt`
- `POST /api/v1/config/stt`
- `GET /api/v1/state`

All HTTP and websocket routes, including `/health`, require bearer token auth.
Raw transcripts are in-memory only by default unless explicit raw transcript
persistence is enabled for debugging.

## Tests

```bash
pytest
```
