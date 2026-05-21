from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

from .models import TranscriptChunk, utc_now


class RawTranscriptPersistence:
    def __init__(self, sqlite_path: str, ttl_seconds: int) -> None:
        self._path = Path(sqlite_path)
        self._ttl_seconds = ttl_seconds
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(self._path)

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS raw_transcript_chunks (
                    device_id TEXT NOT NULL,
                    chunk_id TEXT NOT NULL,
                    seq INTEGER,
                    started_at TEXT NOT NULL,
                    ended_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (device_id, chunk_id)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_raw_transcript_ended_at
                ON raw_transcript_chunks(ended_at)
                """
            )

    def store(self, chunk: TranscriptChunk) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO raw_transcript_chunks
                (device_id, chunk_id, seq, started_at, ended_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    chunk.device_id,
                    chunk.chunk_id,
                    chunk.seq,
                    chunk.started_at.isoformat(),
                    chunk.ended_at.isoformat(),
                    chunk.model_dump_json(),
                ),
            )
            self.cleanup(conn)

    def cleanup(self, conn: sqlite3.Connection | None = None) -> None:
        cutoff = (utc_now() - timedelta(seconds=self._ttl_seconds)).isoformat()
        if conn is not None:
            conn.execute("DELETE FROM raw_transcript_chunks WHERE ended_at < ?", (cutoff,))
            return
        with self._connect() as owned_conn:
            owned_conn.execute("DELETE FROM raw_transcript_chunks WHERE ended_at < ?", (cutoff,))

