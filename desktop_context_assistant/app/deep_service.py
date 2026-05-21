from __future__ import annotations

import time
from typing import Any

from pydantic import ValidationError

from .config import Settings
from .llm_client import LLMClient
from .metrics import Metrics
from .model_json import extract_json_object
from .models import DeepDecision, PushMessage, strip_display_text
from .prompts import DEEP_SYSTEM_PROMPT


def parse_deep_decision(raw: str) -> DeepDecision | None:
    try:
        return DeepDecision.model_validate(extract_json_object(raw))
    except (ValueError, ValidationError):
        return None


def validate_deep_decision(decision: DeepDecision, settings: Settings) -> tuple[bool, str]:
    if not decision.should_push:
        return False, "model_said_no_push"
    if decision.category == "none":
        return False, "category_none"
    if decision.urgency < settings.min_push_urgency:
        return False, "urgency_below_threshold"
    if not decision.message:
        return False, "missing_message"
    decision.message = strip_display_text(decision.message)
    if len(decision.message) > settings.max_push_chars:
        decision.message = decision.message[: settings.max_push_chars].rstrip()
    return True, "ok"


class DeepService:
    def __init__(self, *, settings: Settings, client: LLMClient, metrics: Metrics) -> None:
        self._settings = settings
        self._client = client
        self._metrics = metrics

    async def evaluate(self, payload: dict[str, Any]) -> DeepDecision | None:
        started = time.perf_counter()
        self._metrics.deep_calls += 1
        try:
            raw = await self._client.chat(
                base_url=self._settings.deep_base_url,
                model=self._settings.deep_model,
                system_prompt=DEEP_SYSTEM_PROMPT,
                user_payload=payload,
                timeout_seconds=self._settings.deep_timeout_seconds,
                max_tokens=self._settings.deep_max_tokens,
                temperature=self._settings.deep_temperature,
            )
        except Exception:
            return None
        finally:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            self._metrics.deep_latency_ms.append(elapsed_ms)
        decision = parse_deep_decision(raw)
        if decision is None:
            self._metrics.invalid_model_json += 1
        return decision


def push_from_deep(decision: DeepDecision, settings: Settings) -> PushMessage:
    body = strip_display_text(decision.message or "")
    if len(body) > settings.max_push_chars:
        body = body[: settings.max_push_chars].rstrip()
    display_mode = "streaming" if len(body) > settings.preferred_push_chars else "short_text"
    title = "Heads up" if decision.urgency >= 5 else "Context"
    return PushMessage(
        urgency=decision.urgency,
        category=decision.category,
        title=title,
        body=body,
        display_mode=display_mode,
        ttl_seconds=settings.push_default_ttl_seconds,
        internal_reason=decision.reason,
    )
