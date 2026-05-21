from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from app.config import Settings
from app.main import build_app
from app.stt_service import TranscriptionResult


class FakeTranscriptionService:
    enabled = True
    loaded = True

    def __init__(self, text: str = "I think there are 356 days in a year.") -> None:
        self.text = text
        self.paths: list[Path] = []

    async def health(self) -> bool:
        return True

    def state(self) -> dict[str, object]:
        return {"enabled": True, "loaded": True, "model_size": "fake"}

    async def transcribe(self, audio_path: Path) -> TranscriptionResult:
        self.paths.append(audio_path)
        return TranscriptionResult(text=self.text, language="en", duration_seconds=1.0)


def _settings() -> Settings:
    return Settings(
        auth_token="test",
        deep_evaluation_interval_seconds=0,
        deep_silence_evaluation_seconds=0,
    )


async def test_audio_upload_transcribes_and_ingests():
    fake_stt = FakeTranscriptionService()
    app = build_app(
        settings=_settings(),
        transcription_service=fake_stt,  # type: ignore[arg-type]
        start_background=False,
    )
    transport = httpx.ASGITransport(app=app)
    now = datetime.now(UTC)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/transcript/audio",
            data={
                "device_id": "phone-g1-main",
                "chunk_id": "audio-a",
                "seq": "7",
                "started_at": (now - timedelta(seconds=15)).isoformat(),
                "ended_at": now.isoformat(),
                "metadata": '{"active_display_state":"idle"}',
            },
            files={"audio": ("chunk.m4a", b"fake-audio", "audio/mp4")},
            headers={"Authorization": "Bearer test"},
        )

        assert response.status_code == 200
        assert response.json() == {
            "accepted": True,
            "deduped": False,
            "queued_for_gate": True,
        }
        state = await client.get("/api/v1/state", headers={"Authorization": "Bearer test"})
        tail = state.json()["recent_transcript_tail"]
        assert tail[-1]["text"] == "I think there are 356 days in a year."
        assert tail[-1]["source"] == "glasses_mic_audio"
        assert state.json()["metrics"]["audio_chunks_received"] == 1
        assert fake_stt.paths


async def test_audio_upload_empty_transcript_does_not_queue():
    fake_stt = FakeTranscriptionService(text="")
    app = build_app(
        settings=_settings(),
        transcription_service=fake_stt,  # type: ignore[arg-type]
        start_background=False,
    )
    transport = httpx.ASGITransport(app=app)
    now = datetime.now(UTC)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/transcript/audio",
            data={
                "device_id": "phone-g1-main",
                "chunk_id": "audio-empty",
                "started_at": (now - timedelta(seconds=15)).isoformat(),
                "ended_at": now.isoformat(),
                "metadata": "{}",
            },
            files={"audio": ("chunk.m4a", b"fake-audio", "audio/mp4")},
            headers={"Authorization": "Bearer test"},
        )

        assert response.status_code == 200
        assert response.json()["queued_for_gate"] is False
