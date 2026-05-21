from __future__ import annotations

from contextlib import asynccontextmanager
import json
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket

from .config import Settings, get_settings
from .deep_service import DeepService
from .llm_client import LLMClient, OpenAICompatibleClient
from .metrics import Metrics
from .models import PushAck, TranscriptChunk, TranscriptIngestResponse
from .pipeline import ContextPipeline
from .push_router import PushRouter
from .raw_persistence import RawTranscriptPersistence
from .security import verify_request_auth, verify_websocket_auth
from .stt_service import LocalTranscriptionService, TranscriptionUnavailableError
from .transcript_buffer import TranscriptBuffer


def build_app(
    *,
    settings: Settings | None = None,
    deep_client: LLMClient | None = None,
    transcription_service: LocalTranscriptionService | None = None,
    start_background: bool = True,
) -> FastAPI:
    settings = settings or get_settings()
    metrics = Metrics()
    transcript_buffer = TranscriptBuffer(ttl_seconds=settings.raw_transcript_buffer_seconds)
    raw_persistence = (
        RawTranscriptPersistence(settings.sqlite_path, settings.raw_transcript_buffer_seconds)
        if settings.allow_raw_transcript_persistence
        else None
    )
    deep_service = DeepService(
        settings=settings,
        client=deep_client or OpenAICompatibleClient(),
        metrics=metrics,
    )
    push_router = PushRouter(settings=settings, metrics=metrics)
    stt_service = transcription_service or LocalTranscriptionService(
        settings=settings,
        metrics=metrics,
    )
    pipeline = ContextPipeline(
        settings=settings,
        transcript_buffer=transcript_buffer,
        deep_service=deep_service,
        push_router=push_router,
        metrics=metrics,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_background:
            await pipeline.start()
        yield
        if start_background:
            await pipeline.stop()

    app = FastAPI(title="Desktop Context Assistant", version=settings.version, lifespan=lifespan)
    app.state.settings = settings
    app.state.metrics = metrics
    app.state.transcript_buffer = transcript_buffer
    app.state.raw_persistence = raw_persistence
    app.state.deep_service = deep_service
    app.state.stt_service = stt_service
    app.state.push_router = push_router
    app.state.pipeline = pipeline

    def require_auth(request: Request) -> None:
        verify_request_auth(request, settings)

    def ingest_transcript(chunk: TranscriptChunk) -> TranscriptIngestResponse:
        result = transcript_buffer.ingest(chunk)
        metrics.chunks_received += 1
        if result.deduped:
            metrics.chunks_deduped += 1
            return TranscriptIngestResponse(accepted=True, deduped=True, queued_for_gate=False)
        if raw_persistence is not None:
            raw_persistence.store(chunk)
        queued = pipeline.record_transcript(chunk)
        return TranscriptIngestResponse(accepted=True, deduped=False, queued_for_gate=queued)

    @app.get("/health")
    async def health(_auth: None = Depends(require_auth)) -> dict[str, object]:
        deep_reachable = await deep_service._client.health(  # noqa: SLF001
            base_url=settings.deep_base_url,
            timeout_seconds=min(settings.deep_timeout_seconds, 2),
        )
        return {
            "ok": True,
            "version": settings.version,
            "evaluation_mode": "deep_periodic",
            "gate_model_enabled": False,
            "gate_model_reachable": False,
            "deep_model_reachable": deep_reachable,
            "local_stt_enabled": stt_service.enabled,
            "local_stt_available": await stt_service.health(),
            "local_stt_loaded": stt_service.loaded,
            "active_phone_connections": push_router.active_phone_connections,
        }

    @app.post("/api/v1/transcript/chunk", response_model=TranscriptIngestResponse)
    async def ingest_chunk(
        chunk: TranscriptChunk,
        _auth: None = Depends(require_auth),
    ) -> TranscriptIngestResponse:
        return ingest_transcript(chunk)

    @app.post("/api/v1/transcript/audio", response_model=TranscriptIngestResponse)
    async def ingest_audio(
        device_id: Annotated[str, Form(min_length=1, max_length=128)],
        chunk_id: Annotated[str, Form(min_length=1, max_length=256)],
        started_at: Annotated[datetime, Form()],
        ended_at: Annotated[datetime, Form()],
        seq: Annotated[int | None, Form()] = None,
        session_id: Annotated[str | None, Form(max_length=128)] = None,
        source: Annotated[str, Form(min_length=1, max_length=64)] = "glasses_mic_audio",
        speaker_label: Annotated[str | None, Form(max_length=128)] = None,
        metadata: Annotated[str, Form()] = "{}",
        audio: UploadFile = File(...),
        debug_lc3: UploadFile | None = File(None),
        _auth: None = Depends(require_auth),
    ) -> TranscriptIngestResponse:
        if ended_at < started_at:
            raise HTTPException(status_code=422, detail="ended_at must be >= started_at")
        metadata_obj = _parse_metadata(metadata)
        max_bytes = settings.stt_max_audio_mb * 1024 * 1024
        suffix = Path(audio.filename or "audio.m4a").suffix or ".m4a"
        tmp_path: Path | None = None
        total_bytes = 0
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp_path = Path(tmp.name)
                while True:
                    part = await audio.read(1024 * 1024)
                    if not part:
                        break
                    total_bytes += len(part)
                    if total_bytes > max_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail=f"audio chunk too large; max is {settings.stt_max_audio_mb} MB",
                        )
                    tmp.write(part)
            metrics.audio_chunks_received += 1
            metrics.audio_bytes_received += total_bytes
            if settings.stt_debug_save_audio_uploads:
                _save_debug_audio_upload(tmp_path, chunk_id, suffix, settings)
                if debug_lc3 is not None:
                    await _save_debug_upload_file(debug_lc3, chunk_id, settings)
            try:
                transcript = await stt_service.transcribe(tmp_path)
            except TranscriptionUnavailableError as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            if not transcript.text:
                return TranscriptIngestResponse(
                    accepted=True,
                    deduped=False,
                    queued_for_gate=False,
                )
            metadata_obj.setdefault("audio_content_type", audio.content_type)
            metadata_obj.setdefault("stt_model", settings.stt_model_size)
            if transcript.language:
                metadata_obj.setdefault("stt_language", transcript.language)
            if transcript.duration_seconds is not None:
                metadata_obj.setdefault("audio_duration_seconds", transcript.duration_seconds)
            chunk = TranscriptChunk(
                device_id=device_id,
                session_id=session_id,
                chunk_id=chunk_id,
                seq=seq,
                started_at=started_at.astimezone(UTC),
                ended_at=ended_at.astimezone(UTC),
                text=transcript.text,
                is_final=True,
                confidence=None,
                source=source,
                speaker_label=speaker_label,
                metadata=metadata_obj,
            )
            return ingest_transcript(chunk)
        finally:
            await audio.close()
            if debug_lc3 is not None:
                await debug_lc3.close()
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

    @app.websocket("/api/v1/transcript/stream")
    async def transcript_stream(websocket: WebSocket) -> None:
        if not await verify_websocket_auth(websocket, settings):
            return
        await websocket.accept()
        while True:
            raw = await websocket.receive_json()
            try:
                chunk = TranscriptChunk.model_validate(raw)
                result = transcript_buffer.ingest(chunk)
                metrics.chunks_received += 1
                if result.deduped:
                    metrics.chunks_deduped += 1
                    await websocket.send_json(
                        TranscriptIngestResponse(
                            accepted=True,
                            deduped=True,
                            queued_for_gate=False,
                        ).model_dump()
                    )
                    continue
                if raw_persistence is not None:
                    raw_persistence.store(chunk)
                queued = pipeline.record_transcript(chunk)
                await websocket.send_json(
                    TranscriptIngestResponse(
                        accepted=True,
                        deduped=False,
                        queued_for_gate=queued,
                    ).model_dump()
                )
            except Exception as exc:
                await websocket.send_json({"accepted": False, "error": str(exc)})

    @app.websocket("/api/v1/phone/events")
    async def phone_events(websocket: WebSocket, device_id: str = Query(..., min_length=1)) -> None:
        if not await verify_websocket_auth(websocket, settings):
            return
        await websocket.accept()
        await push_router.websocket_loop(device_id, websocket)

    @app.get("/api/v1/pushes/next")
    async def long_poll_next_push(
        device_id: str = Query(..., min_length=1),
        timeout_seconds: float = Query(25, ge=0, le=60),
        _auth: None = Depends(require_auth),
    ) -> dict[str, object]:
        push = await push_router.next_push(device_id, timeout_seconds)
        if push is None:
            return {"type": "none"}
        return push.event()

    @app.post("/api/v1/pushes/ack")
    async def ack_push(
        ack: PushAck,
        _auth: None = Depends(require_auth),
    ) -> dict[str, object]:
        push_router._last_ack[ack.push_id] = ack  # noqa: SLF001
        return {"accepted": True}

    @app.get("/api/v1/state")
    async def state(_auth: None = Depends(require_auth)) -> dict[str, object]:
        last_deep = pipeline.last_deep_decision
        return {
            "recent_transcript_tail": transcript_buffer.tail(),
            "last_gate_decision": None,
            "last_deep_decision": last_deep.model_dump(mode="json") if last_deep else None,
            "evaluation": pipeline.state(),
            "push_router": push_router.state(),
            "model_health": {
                "gate_enabled": False,
                "deep_base_url": settings.deep_base_url,
                "local_stt": stt_service.state(),
            },
            "cooldown_timers": {
                "time_since_last_push_seconds": push_router.time_since_last_push_seconds(),
                "default_push_cooldown_seconds": settings.default_push_cooldown_seconds,
            },
            "metrics": metrics.snapshot(),
        }

    return app


app = build_app()


def _parse_metadata(raw: str) -> dict[str, object]:
    if not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=422, detail="metadata must be valid JSON") from exc
    if not isinstance(value, dict):
        raise HTTPException(status_code=422, detail="metadata must be a JSON object")
    return value


def _save_debug_audio_upload(path: Path, chunk_id: str, suffix: str, settings: Settings) -> None:
    debug_dir = Path(settings.stt_debug_audio_dir).expanduser()
    debug_dir.mkdir(parents=True, exist_ok=True)
    safe_chunk_id = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in chunk_id)
    target = debug_dir / f"{datetime.now(UTC).strftime('%Y%m%d_%H%M%S_%f')}_{safe_chunk_id}{suffix}"
    shutil.copy2(path, target)


async def _save_debug_upload_file(upload: UploadFile, chunk_id: str, settings: Settings) -> None:
    debug_dir = Path(settings.stt_debug_audio_dir).expanduser()
    debug_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(upload.filename or "debug.bin").suffix or ".bin"
    safe_chunk_id = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in chunk_id)
    target = (
        debug_dir
        / f"{datetime.now(UTC).strftime('%Y%m%d_%H%M%S_%f')}_{safe_chunk_id}_debug{suffix}"
    )
    with target.open("wb") as handle:
        while True:
            part = await upload.read(1024 * 1024)
            if not part:
                break
            handle.write(part)
