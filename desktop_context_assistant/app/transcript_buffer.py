from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta

from .models import TranscriptChunk, utc_now


@dataclass(frozen=True)
class StoredTranscriptChunk:
    chunk: TranscriptChunk
    received_at: datetime


@dataclass(frozen=True)
class IngestResult:
    accepted: bool
    deduped: bool
    chunk: TranscriptChunk | None = None


class TranscriptBuffer:
    def __init__(self, ttl_seconds: int = 120) -> None:
        self.ttl = timedelta(seconds=ttl_seconds)
        self._chunks: deque[StoredTranscriptChunk] = deque()
        self._chunk_keys: set[tuple[str, str]] = set()
        self._seq_keys: set[tuple[str, int]] = set()

    def ingest(self, chunk: TranscriptChunk, now: datetime | None = None) -> IngestResult:
        now = now or utc_now()
        self.cleanup(now)
        chunk_key = (chunk.device_id, chunk.chunk_id)
        seq_key = (chunk.device_id, chunk.seq) if chunk.seq is not None else None
        if chunk_key in self._chunk_keys or (seq_key is not None and seq_key in self._seq_keys):
            return IngestResult(accepted=True, deduped=True, chunk=chunk)
        self._chunks.append(StoredTranscriptChunk(chunk=chunk, received_at=now))
        self._chunk_keys.add(chunk_key)
        if seq_key is not None:
            self._seq_keys.add(seq_key)
        return IngestResult(accepted=True, deduped=False, chunk=chunk)

    def cleanup(self, now: datetime | None = None) -> None:
        now = now or utc_now()
        cutoff = now - self.ttl
        while self._chunks and self._chunks[0].received_at < cutoff:
            stored = self._chunks.popleft()
            self._chunk_keys.discard((stored.chunk.device_id, stored.chunk.chunk_id))
            if stored.chunk.seq is not None:
                self._seq_keys.discard((stored.chunk.device_id, stored.chunk.seq))

    def recent_text(self, seconds: int | None = None, max_chars: int = 8000) -> str:
        now = utc_now()
        cutoff = now - timedelta(seconds=seconds) if seconds is not None else None
        parts: list[str] = []
        for stored in reversed(self._chunks):
            if cutoff is not None and stored.chunk.ended_at < cutoff:
                break
            parts.append(stored.chunk.text)
            if sum(len(p) for p in parts) >= max_chars:
                break
        text = " ".join(reversed(parts))
        if len(text) > max_chars:
            return text[-max_chars:].strip()
        return text.strip()

    def tail(self, limit: int = 20) -> list[dict[str, object]]:
        return [item.chunk.model_dump(mode="json") for item in list(self._chunks)[-limit:]]

    def __len__(self) -> int:
        return len(self._chunks)

