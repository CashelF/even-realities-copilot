from __future__ import annotations

import json
import math
import struct
import wave
from datetime import UTC, datetime, timedelta

import httpx

from app.config import Settings
from app.main import build_app
from app.metrics import Metrics
from app.realtime_audio_service import RealtimeAudioDecisionService


def _write_wav(path, *, sample_rate: int = 16000, seconds: float = 0.1) -> None:
    samples = []
    for index in range(round(sample_rate * seconds)):
        value = round(math.sin(2 * math.pi * 440 * index / sample_rate) * 9000)
        samples.append(value)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(struct.pack(f"<{len(samples)}h", *samples))


class FakeRealtimeWebSocket:
    def __init__(self, final_text: str) -> None:
        self.sent: list[dict[str, object]] = []
        self._events = [
            {"type": "session.updated", "session": {"type": "realtime"}},
            {
                "type": "response.output_text.delta",
                "delta": final_text,
            },
            {"type": "response.output_text.done"},
        ]

    async def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))

    async def recv(self) -> str:
        return json.dumps(self._events.pop(0))


async def test_realtime_audio_decision_service_sends_audio_and_parses_json(tmp_path):
    audio_path = tmp_path / "speech.wav"
    _write_wav(audio_path)
    final_text = (
        '{"should_push":true,"urgency":3,"category":"direct_question",'
        '"message":"The capital of Croatia is Zagreb.","reason":"direct audio question"}'
    )
    fake_ws = FakeRealtimeWebSocket(final_text)
    seen: dict[str, object] = {}

    async def websocket_factory(url: str, headers: dict[str, str]) -> FakeRealtimeWebSocket:
        seen["url"] = url
        seen["authorization"] = headers["Authorization"]
        return fake_ws

    metrics = Metrics()
    service = RealtimeAudioDecisionService(
        settings=Settings(
            auth_token="test",
            stt_provider="openai_realtime",
            openai_realtime_api_key="realtime-test-key",
            openai_realtime_model="gpt-realtime-2",
        ),
        metrics=metrics,
        websocket_factory=websocket_factory,
    )

    decision = await service.evaluate_audio(audio_path=audio_path, user_payload={"user_name": "Cashel"})

    assert decision is not None
    assert decision.message == "The capital of Croatia is Zagreb."
    assert seen["url"] == "wss://api.openai.com/v1/realtime?model=gpt-realtime-2"
    assert seen["authorization"] == "Bearer realtime-test-key"
    assert [event["type"] for event in fake_ws.sent] == ["session.update", "response.create"]
    session = fake_ws.sent[0]["session"]
    assert session["type"] == "realtime"
    assert session["output_modalities"] == ["text"]
    response = fake_ws.sent[1]["response"]
    assert response["conversation"] == "none"
    assert response["output_modalities"] == ["text"]
    content = response["input"][0]["content"]
    assert content[0]["type"] == "input_text"
    assert "Do not enforce cooldown yourself" in content[0]["text"]
    assert content[1]["type"] == "input_audio"
    assert isinstance(content[1]["audio"], str)
    assert metrics.deep_calls == 1
    assert metrics.stt_calls == 0


async def test_audio_upload_realtime_mode_pushes_without_stt(tmp_path):
    audio_path = tmp_path / "speech.wav"
    _write_wav(audio_path)
    final_text = (
        '{"should_push":true,"urgency":3,"category":"direct_question",'
        '"message":"The capital of Croatia is Zagreb.","reason":"direct audio question"}'
    )
    fake_ws = FakeRealtimeWebSocket(final_text)

    async def websocket_factory(url: str, headers: dict[str, str]) -> FakeRealtimeWebSocket:
        return fake_ws

    settings = Settings(
        auth_token="test",
        stt_provider="openai_realtime",
        openai_realtime_api_key="realtime-test-key",
    )
    metrics = Metrics()
    realtime_service = RealtimeAudioDecisionService(
        settings=settings,
        metrics=metrics,
        websocket_factory=websocket_factory,
    )
    app = build_app(
        settings=settings,
        realtime_audio_service=realtime_service,
        start_background=False,
    )
    transport = httpx.ASGITransport(app=app)
    now = datetime.now(UTC)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/transcript/audio",
            data={
                "device_id": "phone-g1-main",
                "chunk_id": "audio-realtime-a",
                "seq": "17",
                "started_at": (now - timedelta(seconds=2)).isoformat(),
                "ended_at": now.isoformat(),
                "metadata": '{"active_display_state":"idle"}',
            },
            files={"audio": ("chunk.wav", audio_path.read_bytes(), "audio/wav")},
            headers={"Authorization": "Bearer test"},
        )

        assert response.status_code == 200
        assert response.json() == {
            "accepted": True,
            "deduped": False,
            "queued_for_gate": False,
        }
        push = await client.get(
            "/api/v1/pushes/next",
            params={"device_id": "phone-g1-main", "timeout_seconds": 0.1},
            headers={"Authorization": "Bearer test"},
        )
        assert push.status_code == 200
        assert push.json()["push"]["body"] == "The capital of Croatia is Zagreb."
        state = await client.get("/api/v1/state", headers={"Authorization": "Bearer test"})
        assert state.json()["metrics"]["stt_calls"] == 0
        assert metrics.deep_calls == 1
        assert state.json()["evaluation"]["recent_evaluations"][-1]["outcome"] == "push_sent"
