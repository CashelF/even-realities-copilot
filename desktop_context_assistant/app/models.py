from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


Category = Literal[
    "none",
    "direct_question",
    "fact_help",
    "correction",
    "name_context",
    "other",
]
DisplayMode = Literal["auto", "short_text", "streaming"]
ActiveDisplayState = Literal["idle", "busy", "unknown"]
AckStatus = Literal["displayed", "dismissed", "failed", "expired"]


def utc_now() -> datetime:
    return datetime.now(UTC)


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


class TranscriptChunk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(min_length=1, max_length=128)
    session_id: str | None = Field(default=None, max_length=128)
    chunk_id: str = Field(min_length=1, max_length=256)
    seq: int | None = Field(default=None, ge=0)
    started_at: datetime
    ended_at: datetime
    text: str = Field(min_length=1, max_length=10_000)
    is_final: bool = True
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    source: str = Field(default="phone_stt", min_length=1, max_length=64)
    speaker_label: str | None = Field(default=None, max_length=128)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("device_id", "chunk_id", "source", "session_id", "speaker_label")
    @classmethod
    def _strip_short_strings(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if value == "":
            return None
        return value

    @field_validator("text")
    @classmethod
    def _normalize_nonempty_text(cls, value: str) -> str:
        normalized = normalize_text(value)
        if not normalized:
            raise ValueError("text must not be empty")
        return normalized

    @model_validator(mode="after")
    def _time_order(self) -> "TranscriptChunk":
        if self.ended_at < self.started_at:
            raise ValueError("ended_at must be >= started_at")
        return self

    @property
    def active_display_state(self) -> ActiveDisplayState:
        raw = self.metadata.get("active_display_state")
        if raw in {"idle", "busy", "unknown"}:
            return raw
        return "unknown"


class TranscriptIngestResponse(BaseModel):
    accepted: bool
    deduped: bool
    queued_for_gate: bool


class DeepDecision(BaseModel):
    should_push: bool = False
    urgency: int = Field(default=0, ge=0, le=5)
    category: Category = "none"
    message: str | None = None
    reason: str = ""

    @field_validator("message")
    @classmethod
    def _clean_message(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = strip_display_text(value)
        return value or None


class PushMessage(BaseModel):
    push_id: str = Field(default_factory=lambda: str(uuid4()))
    created_at: datetime = Field(default_factory=utc_now)
    urgency: int = Field(ge=0, le=5)
    category: Category
    title: str = "Context"
    body: str = Field(min_length=1, max_length=500)
    display_mode: Literal["short_text", "streaming"] = "short_text"
    ttl_seconds: int = Field(default=20, ge=1, le=300)
    requires_ack: bool = True
    internal_reason: str = ""

    def event(self) -> dict[str, Any]:
        return {"type": "push", "push": self.model_dump(mode="json", exclude={"internal_reason"})}

    def is_expired(self, now: datetime | None = None) -> bool:
        now = now or utc_now()
        return (now - self.created_at).total_seconds() > self.ttl_seconds


class PushAck(BaseModel):
    type: Literal["push_ack"]
    push_id: str
    status: AckStatus
    displayed_at: datetime | None = None


def strip_display_text(value: str) -> str:
    value = value.strip()
    if value.startswith("```"):
        value = value.strip("`").strip()
    value = re.sub(r"[*_`#>\[\]]", "", value)
    value = normalize_text(value)
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1].strip()
    return value
