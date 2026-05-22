from __future__ import annotations

import asyncio
import math
import mimetypes
import struct
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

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


class TranscriptionService(Protocol):
    @property
    def enabled(self) -> bool: ...

    @property
    def loaded(self) -> bool: ...

    def state(self) -> dict[str, object]: ...

    async def health(self) -> bool: ...

    async def transcribe(self, audio_path: Path) -> TranscriptionResult: ...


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
            "provider": "local",
            "enabled": self.enabled,
            "loaded": self.loaded,
            "model": self.settings.stt_model_size,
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


class HostedOpenAITranscriptionService:
    def __init__(
        self,
        *,
        settings: Settings,
        metrics: Metrics,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self.settings = settings
        self.metrics = metrics
        self._client_factory = client_factory
        self._transcribe_lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return self.settings.stt_enabled

    @property
    def loaded(self) -> bool:
        return bool(self._api_key())

    def state(self) -> dict[str, object]:
        return {
            "provider": "openai",
            "enabled": self.enabled,
            "loaded": self.loaded,
            "base_url": self.settings.stt_hosted_base_url,
            "model": self.settings.stt_hosted_model,
            "configured": bool(self._api_key()),
            "language": self.settings.stt_language,
            "fallback_to_local": self.settings.stt_fallback_to_local,
        }

    async def health(self) -> bool:
        if not self.enabled or not self._api_key():
            return False
        try:
            async with self._make_client() as client:
                response = await client.get(
                    f"{self.settings.stt_hosted_base_url.rstrip('/')}/models",
                    headers=self._headers(),
                )
            return response.status_code < 500
        except Exception:
            return False

    async def transcribe(self, audio_path: Path) -> TranscriptionResult:
        if not self.enabled:
            raise TranscriptionUnavailableError("hosted STT is disabled")
        if not self._api_key():
            raise TranscriptionUnavailableError(
                "STT_HOSTED_API_KEY or OPENAI_API_KEY is not configured"
            )
        async with self._transcribe_lock:
            started = time.perf_counter()
            try:
                result = await self._transcribe_once(audio_path)
            except Exception as exc:
                if isinstance(exc, TranscriptionUnavailableError):
                    raise
                raise TranscriptionUnavailableError(f"hosted STT request failed: {exc}") from exc
            finally:
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                self.metrics.stt_calls += 1
                self.metrics.stt_latency_ms.append(elapsed_ms)
                self.metrics.stt_latency_ms[:] = self.metrics.stt_latency_ms[-100:]
            if not result.text:
                self.metrics.stt_empty_results += 1
            return result

    async def _transcribe_once(self, audio_path: Path) -> TranscriptionResult:
        url = f"{self.settings.stt_hosted_base_url.rstrip('/')}/audio/transcriptions"
        data = {
            "model": self.settings.stt_hosted_model,
            "response_format": "json",
        }
        if self.settings.stt_language:
            data["language"] = self.settings.stt_language
        if self.settings.stt_hosted_prompt.strip():
            data["prompt"] = self.settings.stt_hosted_prompt.strip()
        content_type = mimetypes.guess_type(audio_path.name)[0] or "audio/wav"
        with audio_path.open("rb") as handle:
            files = {"file": (audio_path.name, handle, content_type)}
            async with self._make_client() as client:
                response = await client.post(
                    url,
                    headers=self._headers(),
                    data=data,
                    files=files,
                )
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise TranscriptionUnavailableError(
                f"hosted STT returned HTTP {exc.response.status_code}"
            ) from exc
        try:
            payload = response.json()
        except ValueError:
            return TranscriptionResult(text=normalize_text(response.text))
        if isinstance(payload, dict):
            text = normalize_text(str(payload.get("text") or ""))
            language = payload.get("language")
            return TranscriptionResult(
                text=text,
                language=str(language) if language else self.settings.stt_language,
                duration_seconds=None,
            )
        return TranscriptionResult(text="")

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key()}"}

    def _make_client(self) -> httpx.AsyncClient:
        if self._client_factory is not None:
            return self._client_factory()
        return httpx.AsyncClient(timeout=self.settings.stt_hosted_timeout_seconds)

    def _api_key(self) -> str:
        return self.settings.stt_hosted_api_key.strip() or self.settings.openai_api_key.strip()


class FallbackTranscriptionService:
    def __init__(
        self,
        *,
        primary: TranscriptionService,
        fallback: TranscriptionService,
    ) -> None:
        self.primary = primary
        self.fallback = fallback

    @property
    def enabled(self) -> bool:
        return self.primary.enabled or self.fallback.enabled

    @property
    def loaded(self) -> bool:
        return self.primary.loaded or self.fallback.loaded

    def state(self) -> dict[str, object]:
        return {
            "provider": "fallback",
            "enabled": self.enabled,
            "loaded": self.loaded,
            "primary": self.primary.state(),
            "fallback": self.fallback.state(),
        }

    async def health(self) -> bool:
        return await self.primary.health() or await self.fallback.health()

    async def transcribe(self, audio_path: Path) -> TranscriptionResult:
        try:
            return await self.primary.transcribe(audio_path)
        except TranscriptionUnavailableError:
            return await self.fallback.transcribe(audio_path)


def build_transcription_service(*, settings: Settings, metrics: Metrics) -> TranscriptionService:
    local = LocalTranscriptionService(settings=settings, metrics=metrics)
    provider = settings.stt_provider.strip().lower()
    if provider in {"openai", "hosted", "openai-compatible"}:
        hosted = HostedOpenAITranscriptionService(settings=settings, metrics=metrics)
        if settings.stt_fallback_to_local:
            return FallbackTranscriptionService(primary=hosted, fallback=local)
        return hosted
    return local


def _wav_to_pcm16_mono_24khz(audio_path: Path) -> bytes:
    with wave.open(str(audio_path), "rb") as wav:
        channels = wav.getnchannels()
        sample_width = wav.getsampwidth()
        sample_rate = wav.getframerate()
        frames = wav.readframes(wav.getnframes())
    samples = _decode_pcm_samples(frames, sample_width)
    if channels > 1:
        samples = _mix_to_mono(samples, channels)
    if sample_rate != 24000:
        samples = _resample_linear(samples, sample_rate, 24000)
    return struct.pack(f"<{len(samples)}h", *samples)


def _decode_pcm_samples(frames: bytes, sample_width: int) -> list[int]:
    if sample_width == 2:
        sample_count = len(frames) // 2
        return list(struct.unpack(f"<{sample_count}h", frames[: sample_count * 2]))
    if sample_width == 1:
        return [(sample - 128) << 8 for sample in frames]
    if sample_width == 4:
        sample_count = len(frames) // 4
        raw = struct.unpack(f"<{sample_count}i", frames[: sample_count * 4])
        return [_clamp_int16(sample >> 16) for sample in raw]
    raise TranscriptionUnavailableError(f"unsupported WAV sample width: {sample_width}")


def _mix_to_mono(samples: list[int], channels: int) -> list[int]:
    if channels <= 1:
        return samples
    mono = []
    usable = len(samples) - (len(samples) % channels)
    for index in range(0, usable, channels):
        mono.append(_clamp_int16(round(sum(samples[index : index + channels]) / channels)))
    return mono


def _resample_linear(samples: list[int], source_rate: int, target_rate: int) -> list[int]:
    if not samples or source_rate <= 0 or source_rate == target_rate:
        return samples
    target_length = max(1, round(len(samples) * target_rate / source_rate))
    if len(samples) == 1:
        return samples * target_length
    ratio = source_rate / target_rate
    resampled = []
    last_index = len(samples) - 1
    for out_index in range(target_length):
        source_position = out_index * ratio
        left = min(int(math.floor(source_position)), last_index)
        right = min(left + 1, last_index)
        fraction = source_position - left
        value = samples[left] + (samples[right] - samples[left]) * fraction
        resampled.append(_clamp_int16(round(value)))
    return resampled


def _clamp_int16(value: int) -> int:
    return max(-32768, min(32767, value))
