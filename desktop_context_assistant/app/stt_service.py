from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from pathlib import Path

from .config import Settings
from .metrics import Metrics
from .models import normalize_text


class TranscriptionUnavailableError(RuntimeError):
    pass


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    language: str | None = None
    duration_seconds: float | None = None


class LocalTranscriptionService:
    def __init__(self, *, settings: Settings, metrics: Metrics) -> None:
        self.settings = settings
        self.metrics = metrics
        self._model = None
        self._load_lock = asyncio.Lock()
        self._transcribe_lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return self.settings.stt_enabled

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def state(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "loaded": self.loaded,
            "model_size": self.settings.stt_model_size,
            "device": self.settings.stt_device,
            "compute_type": self.settings.stt_compute_type,
            "model_dir": self.settings.stt_model_dir,
            "language": self.settings.stt_language,
        }

    async def health(self) -> bool:
        if not self.enabled:
            return False
        try:
            import faster_whisper  # noqa: F401
        except Exception:
            return False
        return True

    async def transcribe(self, audio_path: Path) -> TranscriptionResult:
        if not self.enabled:
            raise TranscriptionUnavailableError("local STT is disabled")
        async with self._transcribe_lock:
            model = await self._ensure_model()
            started = time.perf_counter()
            try:
                result = await asyncio.to_thread(self._transcribe_sync, model, audio_path)
            finally:
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                self.metrics.stt_calls += 1
                self.metrics.stt_latency_ms.append(elapsed_ms)
                self.metrics.stt_latency_ms[:] = self.metrics.stt_latency_ms[-100:]
            if not result.text:
                self.metrics.stt_empty_results += 1
            return result

    async def _ensure_model(self):
        if self._model is not None:
            return self._model
        async with self._load_lock:
            if self._model is not None:
                return self._model
            try:
                from faster_whisper import WhisperModel
            except Exception as exc:
                raise TranscriptionUnavailableError(
                    "faster-whisper is not installed; install desktop backend with the stt extra"
                ) from exc

            model_dir = Path(self.settings.stt_model_dir).expanduser()
            model_dir.mkdir(parents=True, exist_ok=True)
            self._model = await asyncio.to_thread(
                WhisperModel,
                self.settings.stt_model_size,
                device=self.settings.stt_device,
                compute_type=self.settings.stt_compute_type,
                download_root=str(model_dir),
            )
            return self._model

    def _transcribe_sync(self, model, audio_path: Path) -> TranscriptionResult:
        segments, info = model.transcribe(
            str(audio_path),
            language=self.settings.stt_language or None,
            beam_size=self.settings.stt_beam_size,
            vad_filter=True,
            condition_on_previous_text=False,
        )
        text = normalize_text(" ".join(segment.text for segment in segments))
        return TranscriptionResult(
            text=text,
            language=getattr(info, "language", None),
            duration_seconds=getattr(info, "duration", None),
        )
