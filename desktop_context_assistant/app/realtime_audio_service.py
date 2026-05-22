from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .config import Settings
from .deep_service import parse_deep_decision
from .metrics import Metrics
from .models import DeepDecision, normalize_text
from .prompts import REALTIME_AUDIO_DECISION_PROMPT
from .stt_service import TranscriptionUnavailableError, _wav_to_pcm16_mono_24khz


class RealtimeAudioDecisionService:
    def __init__(
        self,
        *,
        settings: Settings,
        metrics: Metrics,
        websocket_factory: Callable[[str, dict[str, str]], Any] | None = None,
    ) -> None:
        self.settings = settings
        self.metrics = metrics
        self._websocket_factory = websocket_factory
        self._ws: Any | None = None
        self._connect_lock = asyncio.Lock()
        self._evaluate_lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return (
            self.settings.stt_enabled
            and self.settings.stt_provider.strip().lower() == "openai_realtime"
        )

    @property
    def loaded(self) -> bool:
        return self._ws is not None

    def state(self) -> dict[str, object]:
        return {
            "provider": "openai_realtime",
            "mode": "audio_to_decision",
            "enabled": self.enabled,
            "loaded": self.loaded,
            "base_url": self.settings.openai_realtime_base_url,
            "model": self.settings.openai_realtime_model,
            "configured": bool(self._api_key()),
            "max_tokens": self.settings.openai_realtime_max_tokens,
            "temperature": self.settings.openai_realtime_temperature,
            "reasoning_effort": self.settings.openai_realtime_reasoning_effort,
            "fallback_to_local": False,
        }

    async def health(self) -> bool:
        return self.settings.stt_enabled and bool(self._api_key())

    async def evaluate_audio(
        self,
        *,
        audio_path: Path,
        user_payload: dict[str, Any],
    ) -> DeepDecision | None:
        if not self.settings.stt_enabled:
            raise TranscriptionUnavailableError("OpenAI Realtime audio mode is disabled")
        if not self._api_key():
            raise TranscriptionUnavailableError(
                "OPENAI_REALTIME_API_KEY or OPENAI_API_KEY is not configured"
            )

        async with self._evaluate_lock:
            started = time.perf_counter()
            self.metrics.deep_calls += 1
            try:
                raw = await self._evaluate_once(audio_path=audio_path, user_payload=user_payload)
            except Exception as exc:
                self._ws = None
                if isinstance(exc, TranscriptionUnavailableError):
                    raise
                raise TranscriptionUnavailableError(
                    f"OpenAI Realtime audio request failed: {exc}"
                ) from exc
            finally:
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                self.metrics.deep_latency_ms.append(elapsed_ms)
                self.metrics.deep_latency_ms[:] = self.metrics.deep_latency_ms[-100:]

        decision = parse_deep_decision(raw)
        if decision is None:
            self.metrics.invalid_model_json += 1
        return decision

    async def _evaluate_once(self, *, audio_path: Path, user_payload: dict[str, Any]) -> str:
        audio = _wav_to_pcm16_mono_24khz(audio_path)
        if not audio:
            return '{"should_push":false,"urgency":0,"category":"none","message":null,"reason":"empty audio"}'
        websocket = await self._ensure_websocket()
        await self._ws_send(
            websocket,
            {
                "type": "response.create",
                "response": {
                    "conversation": "none",
                    "output_modalities": ["text"],
                    "instructions": REALTIME_AUDIO_DECISION_PROMPT,
                    "max_output_tokens": self.settings.openai_realtime_max_tokens,
                    "metadata": {"purpose": "context_scout_audio_decision"},
                    "input": [
                        {
                            "type": "message",
                            "role": "user",
                            "content": [
                                {
                                    "type": "input_text",
                                    "text": _context_text(user_payload),
                                },
                                {
                                    "type": "input_audio",
                                    "audio": base64.b64encode(audio).decode("ascii"),
                                },
                            ],
                        }
                    ],
                },
            },
        )
        return await self._wait_for_text_response(websocket)

    async def _ensure_websocket(self) -> Any:
        if self._ws is not None:
            return self._ws
        async with self._connect_lock:
            if self._ws is not None:
                return self._ws
            self._ws = await self._connect_websocket()
            await self._configure_session(self._ws)
            return self._ws

    async def _connect_websocket(self) -> Any:
        url = self._websocket_url()
        headers = {"Authorization": f"Bearer {self._api_key()}"}
        if self._websocket_factory is not None:
            websocket = self._websocket_factory(url, headers)
            if asyncio.iscoroutine(websocket):
                return await websocket
            return websocket
        try:
            import websockets
        except Exception as exc:
            raise TranscriptionUnavailableError(
                "websockets is not installed; install desktop backend dependencies"
            ) from exc
        try:
            return await websockets.connect(url, additional_headers=headers, ping_interval=20)
        except TypeError:
            return await websockets.connect(url, extra_headers=headers, ping_interval=20)

    async def _configure_session(self, websocket: Any) -> None:
        session: dict[str, object] = {
            "type": "realtime",
            "model": self.settings.openai_realtime_model,
            "instructions": REALTIME_AUDIO_DECISION_PROMPT,
            "output_modalities": ["text"],
            "max_output_tokens": self.settings.openai_realtime_max_tokens,
            "audio": {
                "input": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "turn_detection": None,
                }
            },
        }
        reasoning_effort = self.settings.openai_realtime_reasoning_effort.strip()
        if reasoning_effort:
            session["reasoning"] = {"effort": reasoning_effort}
        await self._ws_send(websocket, {"type": "session.update", "session": session})

    async def _wait_for_text_response(self, websocket: Any) -> str:
        deadline = time.monotonic() + self.settings.openai_realtime_timeout_seconds
        text_parts: list[str] = []
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TranscriptionUnavailableError("OpenAI Realtime audio request timed out")
            raw_event = await asyncio.wait_for(self._ws_recv(websocket), timeout=remaining)
            event = self._parse_event(raw_event)
            event_type = str(event.get("type") or "")
            if event_type == "error" or event.get("error"):
                raise TranscriptionUnavailableError(
                    f"OpenAI Realtime audio error: {event.get('error') or event}"
                )
            if event_type in {"response.output_text.delta", "response.text.delta"}:
                if event.get("delta"):
                    text_parts.append(str(event["delta"]))
                continue
            if event_type in {"response.output_text.done", "response.text.done"}:
                if event.get("text"):
                    return normalize_text(str(event["text"]))
                if text_parts:
                    return normalize_text("".join(text_parts))
            if event_type == "response.done":
                text = _extract_response_text(event)
                if text:
                    return text
                if text_parts:
                    return normalize_text("".join(text_parts))

    def _websocket_url(self) -> str:
        url = self.settings.openai_realtime_base_url.rstrip("/")
        if "model=" in url:
            return url
        separator = "&" if "?" in url else "?"
        return f"{url}{separator}model={quote(self.settings.openai_realtime_model)}"

    def _api_key(self) -> str:
        return (
            self.settings.openai_realtime_api_key.strip()
            or self.settings.openai_api_key.strip()
        )

    async def _ws_send(self, websocket: Any, event: dict[str, object]) -> None:
        result = websocket.send(json.dumps(event))
        if asyncio.iscoroutine(result):
            await result

    async def _ws_recv(self, websocket: Any) -> str | bytes:
        result = websocket.recv()
        if asyncio.iscoroutine(result):
            return await result
        return result

    def _parse_event(self, event: str | bytes) -> dict[str, object]:
        if isinstance(event, bytes):
            event = event.decode("utf-8")
        try:
            payload = json.loads(event)
        except ValueError:
            return {}
        return payload if isinstance(payload, dict) else {}


def _context_text(user_payload: dict[str, Any]) -> str:
    return (
        "Evaluate this audio chunk for a smart-glasses nudge. "
        "Use this context JSON only for settings, recent pushes, and recent transcript tail. "
        "Do not enforce cooldown yourself; the backend handles cooldown. "
        "Return only the required JSON decision.\n"
        f"{json.dumps(user_payload, default=str, separators=(',', ':'))}"
    )


def _extract_response_text(event: dict[str, object]) -> str:
    response = event.get("response")
    if not isinstance(response, dict):
        return ""
    texts: list[str] = []
    for item in response.get("output") or []:
        if not isinstance(item, dict):
            continue
        for content in item.get("content") or []:
            if not isinstance(content, dict):
                continue
            for key in ("text", "transcript"):
                value = content.get(key)
                if isinstance(value, str) and value.strip():
                    texts.append(value)
    return normalize_text(" ".join(texts))
