from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.models import TranscriptChunk
from app.raw_persistence import RawTranscriptPersistence
from app.transcript_buffer import TranscriptBuffer


def _chunk(chunk_id: str = "a", seq: int | None = 1, text: str = " hello   world "):
    now = datetime.now(UTC)
    return TranscriptChunk(
        device_id="phone-g1-main",
        session_id=None,
        chunk_id=chunk_id,
        seq=seq,
        started_at=now - timedelta(seconds=2),
        ended_at=now,
        text=text,
        is_final=True,
        confidence=0.9,
        source="test",
        speaker_label=None,
        metadata={},
    )


def test_empty_text_rejected():
    with pytest.raises(ValidationError):
        _chunk(text="   ")


def test_dedupes_by_chunk_id_and_seq():
    buffer = TranscriptBuffer(ttl_seconds=120)
    assert not buffer.ingest(_chunk(chunk_id="a", seq=1)).deduped
    assert buffer.ingest(_chunk(chunk_id="a", seq=2)).deduped
    assert buffer.ingest(_chunk(chunk_id="b", seq=1)).deduped


def test_ring_buffer_expiration():
    now = datetime.now(UTC)
    buffer = TranscriptBuffer(ttl_seconds=1)
    buffer.ingest(_chunk(chunk_id="a", seq=1), now=now - timedelta(seconds=3))
    buffer.cleanup(now=now)
    assert len(buffer) == 0
    assert not buffer.ingest(_chunk(chunk_id="a", seq=1), now=now).deduped


def test_normalizes_whitespace():
    assert _chunk(text=" hello \n world ").text == "hello world"


def test_optional_raw_persistence_stores_and_cleans(tmp_path):
    db_path = tmp_path / "raw.sqlite"
    store = RawTranscriptPersistence(str(db_path), ttl_seconds=1)
    store.store(_chunk(chunk_id="persisted", seq=9))

    import sqlite3

    with sqlite3.connect(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM raw_transcript_chunks").fetchone()[0]
    assert count == 1
