from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime


@dataclass
class Metrics:
    chunks_received: int = 0
    chunks_deduped: int = 0
    audio_chunks_received: int = 0
    audio_bytes_received: int = 0
    stt_calls: int = 0
    stt_latency_ms: list[int] = field(default_factory=list)
    stt_empty_results: int = 0
    deep_calls: int = 0
    deep_latency_ms: list[int] = field(default_factory=list)
    pushes_sent: int = 0
    pushes_suppressed: int = 0
    cooldown_suppressions: int = 0
    invalid_model_json: int = 0
    websocket_reconnects: int = 0

    def snapshot(self) -> dict[str, object]:
        return {
            "chunks_received": self.chunks_received,
            "chunks_deduped": self.chunks_deduped,
            "audio_chunks_received": self.audio_chunks_received,
            "audio_bytes_received": self.audio_bytes_received,
            "stt_calls": self.stt_calls,
            "stt_latency_ms_last": self.stt_latency_ms[-10:],
            "stt_empty_results": self.stt_empty_results,
            "deep_calls": self.deep_calls,
            "deep_latency_ms_last": self.deep_latency_ms[-10:],
            "pushes_sent": self.pushes_sent,
            "pushes_suppressed": self.pushes_suppressed,
            "cooldown_suppressions": self.cooldown_suppressions,
            "invalid_model_json": self.invalid_model_json,
            "websocket_reconnects": self.websocket_reconnects,
            "reported_at": datetime.now(UTC).isoformat(),
        }
