from __future__ import annotations

import argparse
import asyncio
import os
import time
from pathlib import Path

from app.config import Settings
from app.metrics import Metrics
from app.realtime_audio_service import RealtimeAudioDecisionService
from app.stt_service import LocalTranscriptionService


async def bench_realtime_audio_decision(audio_path: Path, runs: int) -> None:
    settings = Settings(
        auth_token="bench",
        stt_provider="openai_realtime",
        openai_realtime_base_url="wss://api.openai.com/v1/realtime",
        openai_realtime_model=os.environ.get("OPENAI_REALTIME_MODEL", "gpt-realtime-2"),
        openai_realtime_api_key=os.environ.get("OPENAI_REALTIME_API_KEY", ""),
        openai_api_key=os.environ.get("OPENAI_API_KEY", ""),
    )
    service = RealtimeAudioDecisionService(settings=settings, metrics=Metrics())
    print(f"realtime_audio_configured={service.state()['configured']}")
    for index in range(runs):
        started = time.perf_counter()
        result = await service.evaluate_audio(
            audio_path=audio_path,
            user_payload={
                "user_name": "Cashel",
                "recent_transcript": "",
                "last_pushes": [],
                "time_since_last_push_seconds": 999,
                "active_display_state": "idle",
                "settings": {"push_cooldown_seconds": 90, "minimum_urgency": 3},
            },
        )
        elapsed = time.perf_counter() - started
        message = None if result is None else result.message
        print(f"realtime_audio_run_{index}_seconds={elapsed:.3f} message={message!r}")


async def bench_local(audio_path: Path, runs: int) -> None:
    settings = Settings(
        auth_token="bench",
        stt_provider="local",
        stt_model_size="large-v3-turbo",
        stt_device="cuda",
        stt_compute_type="int8",
        stt_model_dir="./models/whisper",
        stt_language="en",
    )
    service = LocalTranscriptionService(settings=settings, metrics=Metrics())
    for index in range(runs):
        started = time.perf_counter()
        result = await service.transcribe(audio_path)
        elapsed = time.perf_counter() - started
        print(f"local_run_{index}_seconds={elapsed:.3f} text={result.text!r}")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("audio_path", type=Path)
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    audio_path = args.audio_path.expanduser()
    print(f"audio={audio_path} bytes={audio_path.stat().st_size}")
    await bench_realtime_audio_decision(audio_path, args.runs)
    await bench_local(audio_path, args.runs)


if __name__ == "__main__":
    asyncio.run(main())
