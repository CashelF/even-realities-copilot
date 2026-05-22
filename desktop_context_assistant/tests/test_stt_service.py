from __future__ import annotations

import math
import struct
import wave

import httpx

from app.config import Settings
from app.main import build_app
from app.metrics import Metrics
from app.stt_service import (
    HostedOpenAITranscriptionService,
    _wav_to_pcm16_mono_24khz,
    build_transcription_service,
)


async def test_hosted_openai_transcription_service_posts_audio(tmp_path):
    audio_path = tmp_path / "chunk.wav"
    audio_path.write_bytes(b"fake-wav")
    seen: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["authorization"] = request.headers.get("authorization")
        body = await request.aread()
        seen["body"] = body
        return httpx.Response(200, json={"text": "Glasses, what is the capital of Nebraska?"})

    transport = httpx.MockTransport(handler)
    metrics = Metrics()
    service = HostedOpenAITranscriptionService(
        settings=Settings(
            auth_token="test",
            stt_provider="openai",
            stt_hosted_api_key="hosted-test-key",
            stt_hosted_model="gpt-4o-mini-transcribe",
            stt_language="en",
        ),
        metrics=metrics,
        client_factory=lambda: httpx.AsyncClient(transport=transport, timeout=5),
    )

    result = await service.transcribe(audio_path)

    assert result.text == "Glasses, what is the capital of Nebraska?"
    assert result.language == "en"
    assert seen["url"] == "https://api.openai.com/v1/audio/transcriptions"
    assert seen["authorization"] == "Bearer hosted-test-key"
    assert b'gpt-4o-mini-transcribe' in seen["body"]
    assert metrics.stt_calls == 1
    assert metrics.stt_empty_results == 0


def test_build_transcription_service_can_select_hosted_provider():
    service = build_transcription_service(
        settings=Settings(
            auth_token="test",
            stt_provider="openai",
            stt_hosted_api_key="hosted-test-key",
        ),
        metrics=Metrics(),
    )

    state = service.state()
    assert state["provider"] == "openai"
    assert state["configured"] is True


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


def test_wav_to_pcm16_mono_24khz_resamples(tmp_path):
    audio_path = tmp_path / "speech.wav"
    _write_wav(audio_path, sample_rate=16000, seconds=0.1)

    pcm = _wav_to_pcm16_mono_24khz(audio_path)

    assert len(pcm) == 2400 * 2


def test_realtime_provider_does_not_select_transcription_service():
    service = build_transcription_service(
        settings=Settings(
            auth_token="test",
            stt_provider="openai_realtime",
            openai_realtime_api_key="realtime-test-key",
        ),
        metrics=Metrics(),
    )

    state = service.state()
    assert state["provider"] == "local"


async def test_stt_config_endpoint_can_switch_local_model():
    app = build_app(settings=Settings(auth_token="test"), start_background=False)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        initial = await client.get(
            "/api/v1/config/stt",
            headers={"Authorization": "Bearer test"},
        )
        assert initial.status_code == 200
        assert initial.json()["provider"] == "local"

        updated = await client.post(
            "/api/v1/config/stt",
            json={
                "provider": "local",
                "model": "large-v3-turbo",
                "device": "cuda",
                "compute_type": "int8",
            },
            headers={"Authorization": "Bearer test"},
        )
        assert updated.status_code == 200
        assert updated.json()["provider"] == "local"
        assert updated.json()["model"] == "large-v3-turbo"
        assert updated.json()["device"] == "cuda"
        assert updated.json()["compute_type"] == "int8"


async def test_stt_config_endpoint_can_switch_realtime_model():
    app = build_app(settings=Settings(auth_token="test"), start_background=False)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        updated = await client.post(
            "/api/v1/config/stt",
            json={
                "provider": "openai_realtime",
                "model": "gpt-realtime-2",
            },
            headers={"Authorization": "Bearer test"},
        )
        assert updated.status_code == 200
        assert updated.json()["provider"] == "openai_realtime"
        assert updated.json()["model"] == "gpt-realtime-2"
        assert updated.json()["mode"] == "audio_to_decision"
