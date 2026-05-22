from __future__ import annotations

import asyncio
import re
from collections import deque
from dataclasses import dataclass

from .config import Settings
from .deep_service import DeepService, push_from_deep, validate_deep_decision
from .metrics import Metrics
from .models import DeepDecision, TranscriptChunk, utc_now
from .push_router import PushRouter
from .transcript_buffer import TranscriptBuffer


@dataclass(frozen=True)
class EvaluationBatch:
    chunks: list[TranscriptChunk]

    @property
    def device_id(self) -> str:
        return self.chunks[-1].device_id

    @property
    def active_display_state(self) -> str:
        return self.chunks[-1].active_display_state

    @property
    def new_transcript_text(self) -> str:
        return " ".join(chunk.text for chunk in self.chunks if chunk.is_final).strip()


@dataclass(frozen=True)
class EvaluationRecord:
    evaluated_at: str
    device_id: str
    new_transcript: str
    recent_transcript: str
    active_display_state: str
    decision: dict[str, object] | None
    outcome: str
    reason: str
    push_id: str | None = None


class ContextPipeline:
    def __init__(
        self,
        *,
        settings: Settings,
        transcript_buffer: TranscriptBuffer,
        deep_service: DeepService,
        push_router: PushRouter,
        metrics: Metrics,
    ) -> None:
        self.settings = settings
        self.transcript_buffer = transcript_buffer
        self.deep_service = deep_service
        self.push_router = push_router
        self.metrics = metrics
        self._pending_chunks: list[TranscriptChunk] = []
        self._pending_event = asyncio.Event()
        self._first_pending_chunk_at = utc_now()
        self._last_chunk_at = utc_now()
        self._last_evaluation_started_at = utc_now()
        self._last_deep_decision: DeepDecision | None = None
        self._recent_evaluations: deque[EvaluationRecord] = deque(maxlen=20)
        self._evaluator_task: asyncio.Task[None] | None = None
        self._stopping = False

    @property
    def last_deep_decision(self) -> DeepDecision | None:
        return self._last_deep_decision

    async def start(self) -> None:
        self._stopping = False
        self._evaluator_task = asyncio.create_task(
            self._evaluation_worker(),
            name="deep-periodic-evaluator",
        )

    async def stop(self) -> None:
        self._stopping = True
        self._pending_event.set()
        if self._evaluator_task is not None:
            self._evaluator_task.cancel()
            await asyncio.gather(self._evaluator_task, return_exceptions=True)

    def record_transcript(self, chunk: TranscriptChunk) -> bool:
        if not chunk.is_final:
            return False
        if not self._pending_chunks:
            self._first_pending_chunk_at = utc_now()
        self._pending_chunks.append(chunk)
        self._last_chunk_at = utc_now()
        self._pending_event.set()
        return True

    def state(self) -> dict[str, object]:
        return {
            "mode": "deep_periodic",
            "pending_chunks": len(self._pending_chunks),
            "seconds_since_last_chunk": int((utc_now() - self._last_chunk_at).total_seconds()),
            "seconds_since_last_evaluation": int(
                (utc_now() - self._last_evaluation_started_at).total_seconds()
            ),
            "deep_evaluation_interval_seconds": self.settings.deep_evaluation_interval_seconds,
            "deep_silence_evaluation_seconds": self.settings.deep_silence_evaluation_seconds,
            "deep_recent_transcript_seconds": self.settings.deep_recent_transcript_seconds,
            "deep_incomplete_grace_seconds": self.settings.deep_incomplete_grace_seconds,
            "deep_incomplete_max_wait_seconds": self.settings.deep_incomplete_max_wait_seconds,
            "pending_text_looks_incomplete": _looks_like_incomplete_utterance(
                EvaluationBatch(self._pending_chunks).new_transcript_text
            )
            if self._pending_chunks
            else False,
            "recent_evaluations": [
                {
                    "evaluated_at": item.evaluated_at,
                    "device_id": item.device_id,
                    "new_transcript": item.new_transcript,
                    "recent_transcript": item.recent_transcript,
                    "active_display_state": item.active_display_state,
                    "decision": item.decision,
                    "outcome": item.outcome,
                    "reason": item.reason,
                    "push_id": item.push_id,
                }
                for item in self._recent_evaluations
            ],
        }

    async def _evaluation_worker(self) -> None:
        while not self._stopping:
            await self._pending_event.wait()
            if self._stopping:
                return
            await self._wait_until_due()
            batch = self._take_pending_batch()
            if batch is None:
                continue
            await self._run_deep(batch)
            if not self._pending_chunks:
                self._pending_event.clear()

    async def _wait_until_due(self) -> None:
        while not self._stopping and self._pending_chunks:
            now = utc_now()
            seconds_since_last_eval = (now - self._last_evaluation_started_at).total_seconds()
            seconds_since_last_chunk = (now - self._last_chunk_at).total_seconds()
            interval_due = seconds_since_last_eval >= self.settings.deep_evaluation_interval_seconds
            silence_due = seconds_since_last_chunk >= self.settings.deep_silence_evaluation_seconds
            if interval_due or silence_due:
                split_wait = self._split_utterance_wait_seconds(now)
                if split_wait is None:
                    return
                await asyncio.sleep(max(0.1, min(0.5, split_wait)))
                continue
            interval_wait = self.settings.deep_evaluation_interval_seconds - seconds_since_last_eval
            silence_wait = self.settings.deep_silence_evaluation_seconds - seconds_since_last_chunk
            await asyncio.sleep(max(0.1, min(1.0, interval_wait, silence_wait)))

    def _split_utterance_wait_seconds(self, now) -> float | None:
        if not self._pending_chunks:
            return None
        text = EvaluationBatch(self._pending_chunks).new_transcript_text
        if not _looks_like_incomplete_utterance(text):
            return None
        age = (now - self._first_pending_chunk_at).total_seconds()
        if age >= self.settings.deep_incomplete_max_wait_seconds:
            return None
        return min(
            self.settings.deep_incomplete_grace_seconds,
            self.settings.deep_incomplete_max_wait_seconds - age,
        )

    def _take_pending_batch(self) -> EvaluationBatch | None:
        if not self._pending_chunks:
            return None
        chunks = self._pending_chunks
        self._pending_chunks = []
        self._first_pending_chunk_at = utc_now()
        return EvaluationBatch(chunks=chunks)

    async def _run_deep(self, batch: EvaluationBatch) -> None:
        self._last_evaluation_started_at = utc_now()
        payload = {
            "user_name": self.settings.user_name,
            "last_pushes": [
                push.model_dump(mode="json", exclude={"internal_reason"})
                for push in self.push_router.recent_effective_pushes[-5:]
            ],
            "time_since_last_push_seconds": self.push_router.time_since_last_push_seconds(),
            "active_display_state": batch.active_display_state,
            "settings": {
                "push_cooldown_seconds": self.settings.default_push_cooldown_seconds,
                "minimum_urgency": self.settings.min_push_urgency,
                "preferred_push_chars": self.settings.preferred_push_chars,
                "max_push_chars": self.settings.max_push_chars,
            },
            "style": "quiet smart-glasses fact or correction nudge",
            "recent_transcript": self.transcript_buffer.recent_text(
                seconds=self.settings.deep_recent_transcript_seconds
            ),
            "new_transcript_since_last_evaluation": batch.new_transcript_text,
        }
        if _looks_like_low_signal_transcript(batch.new_transcript_text):
            self._record_evaluation(batch, payload, None, "no_push", "low_signal_prefilter")
            return
        decision = await self.deep_service.evaluate(payload)
        if decision is None:
            self._record_evaluation(batch, payload, None, "no_decision", "model_invalid_or_failed")
            return
        self._last_deep_decision = decision
        ok, reason = validate_deep_decision(decision, self.settings)
        if not ok:
            self._record_evaluation(batch, payload, decision, "no_push", reason)
            return
        if not self._message_is_grounded(decision, payload):
            self.metrics.pushes_suppressed += 1
            self._record_evaluation(batch, payload, decision, "suppressed", "ungrounded")
            return
        push = push_from_deep(decision, self.settings)
        enqueued, reason = await self.push_router.enqueue(batch.device_id, push)
        self._record_evaluation(
            batch,
            payload,
            decision,
            "push_sent" if enqueued else "suppressed",
            reason,
            push.push_id if enqueued else None,
        )

    async def apply_external_decision(
        self,
        *,
        device_id: str,
        active_display_state: str,
        new_input: str,
        decision: DeepDecision | None,
    ) -> bool:
        payload = {
            "recent_transcript": self.transcript_buffer.recent_text(
                seconds=self.settings.deep_recent_transcript_seconds
            ),
            "new_transcript_since_last_evaluation": new_input,
        }
        if decision is None:
            self._record_evaluation_fields(
                device_id=device_id,
                active_display_state=active_display_state,
                new_transcript=new_input,
                recent_transcript=str(payload["recent_transcript"]),
                decision=None,
                outcome="no_decision",
                reason="model_invalid_or_failed",
            )
            return False
        self._last_deep_decision = decision
        ok, reason = validate_deep_decision(decision, self.settings)
        if not ok:
            self._record_evaluation_fields(
                device_id=device_id,
                active_display_state=active_display_state,
                new_transcript=new_input,
                recent_transcript=str(payload["recent_transcript"]),
                decision=decision,
                outcome="no_push",
                reason=reason,
            )
            return False
        if not self._message_is_grounded(decision, payload):
            self.metrics.pushes_suppressed += 1
            self._record_evaluation_fields(
                device_id=device_id,
                active_display_state=active_display_state,
                new_transcript=new_input,
                recent_transcript=str(payload["recent_transcript"]),
                decision=decision,
                outcome="suppressed",
                reason="ungrounded",
            )
            return False
        push = push_from_deep(decision, self.settings)
        enqueued, reason = await self.push_router.enqueue(device_id, push)
        self._record_evaluation_fields(
            device_id=device_id,
            active_display_state=active_display_state,
            new_transcript=new_input,
            recent_transcript=str(payload["recent_transcript"]),
            decision=decision,
            outcome="push_sent" if enqueued else "suppressed",
            reason=reason,
            push_id=push.push_id if enqueued else None,
        )
        return enqueued

    def _record_evaluation(
        self,
        batch: EvaluationBatch,
        payload: dict[str, object],
        decision: DeepDecision | None,
        outcome: str,
        reason: str,
        push_id: str | None = None,
    ) -> None:
        self._record_evaluation_fields(
            device_id=batch.device_id,
            active_display_state=batch.active_display_state,
            new_transcript=batch.new_transcript_text,
            recent_transcript=str(payload.get("recent_transcript") or ""),
            decision=decision,
            outcome=outcome,
            reason=reason,
            push_id=push_id,
        )

    def _record_evaluation_fields(
        self,
        *,
        device_id: str,
        active_display_state: str,
        new_transcript: str,
        recent_transcript: str,
        decision: DeepDecision | None,
        outcome: str,
        reason: str,
        push_id: str | None = None,
    ) -> None:
        self._recent_evaluations.append(
            EvaluationRecord(
                evaluated_at=utc_now().isoformat(),
                device_id=device_id,
                new_transcript=new_transcript,
                recent_transcript=recent_transcript,
                active_display_state=active_display_state,
                decision=decision.model_dump(mode="json") if decision else None,
                outcome=outcome,
                reason=reason,
                push_id=push_id,
            )
        )

    def _message_is_grounded(self, decision: DeepDecision, payload: dict[str, object]) -> bool:
        if not decision.message:
            return True
        grounding_text = " ".join(
            [
                str(payload.get("recent_transcript") or ""),
                str(payload.get("new_transcript_since_last_evaluation") or ""),
            ]
        ).lower()
        if not _looks_like_prior_context_request(grounding_text):
            return True
        missing = [
            phrase
            for phrase in _significant_proper_phrases(decision.message, self.settings.user_name)
            if phrase.lower() not in grounding_text
        ]
        return not missing


def _significant_proper_phrases(text: str, user_name: str) -> list[str]:
    common = {
        "A",
        "An",
        "The",
        "This",
        "That",
        "It",
        "Context",
        "Note",
        "Reminder",
    }
    phrases: list[str] = []
    for match in re.finditer(r"\b[A-Z][A-Za-z0-9'’-]*(?:\s+[A-Z][A-Za-z0-9'’-]*)*\b", text):
        phrase = match.group(0).strip()
        if not phrase or phrase == user_name or phrase in common:
            continue
        phrases.append(phrase)
    for quoted in re.findall(r"['\"]([^'\"]{2,80})['\"]", text):
        if any(char.isupper() for char in quoted):
            phrases.append(quoted.strip())
    return list(dict.fromkeys(phrases))


def _looks_like_prior_context_request(text: str) -> bool:
    return bool(
        re.search(
            r"\b(mentioned|said|earlier|before|remember|what was|what's the name|last "
            r"(week|night|time|meeting|call)|yesterday)\b",
            text,
            re.I,
        )
    )


def _looks_like_low_signal_transcript(text: str) -> bool:
    normalized = re.sub(r"\s+", " ", text).strip().lower()
    if not normalized:
        return True
    if not re.search(r"[a-z0-9]", normalized):
        return True
    if re.search(
        r"\?|"
        r"\b(glasses|what|who|where|when|why|how|which|capital|correct|actually|"
        r"days?|years?|equals?|command|error|remember|mean|means)\b|"
        r"\d",
        normalized,
    ):
        return False

    compact = re.sub(r"[^a-z0-9']+", " ", normalized).strip()
    if compact in {
        "you",
        "thank you",
        "thanks",
        "thanks for watching",
        "bye",
        "goodbye",
    }:
        return True

    words = re.findall(r"[a-z0-9']+", normalized)
    if not words:
        return True
    filler_words = {
        "ah",
        "aha",
        "alright",
        "anyway",
        "cool",
        "er",
        "huh",
        "hm",
        "hmm",
        "like",
        "mhm",
        "mm",
        "mmm",
        "no",
        "okay",
        "ok",
        "right",
        "sure",
        "uh",
        "um",
        "yeah",
        "yep",
        "yes",
    }
    if len(words) <= 4 and all(word in filler_words for word in words):
        return True
    return False


def _looks_like_incomplete_utterance(text: str) -> bool:
    normalized = re.sub(r"\s+", " ", text).strip()
    if not normalized:
        return False
    lowered = normalized.lower()
    if re.search(r"[-–—]\s*$", normalized):
        return True
    if re.search(r"\bor\s+\d{1,3}\s*$", lowered):
        return True
    words = re.findall(r"[a-z0-9']+", lowered)
    if not words:
        return False
    trailing_words = {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "how",
        "in",
        "is",
        "like",
        "of",
        "on",
        "or",
        "should",
        "the",
        "to",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
    }
    if words[-1] in trailing_words:
        return True
    if len(words) <= 4 and any(
        word in words for word in {"what", "where", "who", "when", "why", "how"}
    ):
        return True
    return False
