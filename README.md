# Even Realities Copilot

Local/private smart-glasses context assistant prototype.

## Components

- `desktop_context_assistant/` - FastAPI backend that ingests phone transcript
  chunks, keeps a short raw transcript buffer, periodically evaluates new
  speech with a warm local deep model, and sends short fact/correction push
  events back to the phone. Memory/search layers are intentionally left out for
  later OpenClaw integration.
- `reference/even-g1-companion/` - cloned Even G1 companion app reference with
  Context Scout integration files added. The BLE protocol, dual-leg connection
  handling, reconnect behavior, and text rendering paths remain from the
  reference app.

## Backend Quick Start

```bash
cd desktop_context_assistant
conda create -n context-assistant python=3.12
conda activate context-assistant
pip install -e ".[dev]"
cp .env.example .env
```

Start the model endpoint and backend together:

```bash
./scripts/run_local_stack.sh
```

Keep the backend reachable only over Tailscale, and set a non-default bearer
token in `.env`.

## Phone App

Open `reference/even-g1-companion` as the Flutter app. In Settings, configure
Context Scout:

- desktop backend URL
- bearer token
- device ID
- WebSocket/long-poll preferences
- push display mode
- navigation/call HUD mute behavior
- debug transcript input

The debug transcript source lets the flow run before a real phone STT adapter is
connected.
