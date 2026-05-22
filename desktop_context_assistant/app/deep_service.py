from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from .config import Settings
from .llm_client import LLMClient
from .metrics import Metrics
from .model_json import extract_json_object
from .models import Category, DeepDecision, PushMessage, strip_display_text
from .prompts import DEEP_SYSTEM_PROMPT


DEEP_PROVIDERS = {"local", "deepseek"}
VALID_CATEGORIES = set(Category.__args__)
DEEPSEEK_RETRY_MIN_TOKENS = 300

DEEP_JSON_REPAIR_SUFFIX = """

The previous model output could not be parsed by the app. Return only a single JSON object now.
No markdown, no prose, no reasoning text, no extra keys.
Use exactly this shape:
{"should_push":false,"urgency":0,"category":"none","message":null,"reason":"brief reason"}
or, when a push is useful:
{"should_push":true,"urgency":3,"category":"direct_question","message":"short answer","reason":"brief reason"}
Valid categories: direct_question, fact_help, correction, name_context, other, none.
"""


@dataclass(frozen=True)
class DeepProviderConfig:
    provider: str
    base_url: str
    model: str
    timeout_seconds: float
    max_tokens: int
    temperature: float
    api_key: str | None = None
    json_mode: bool = False
    thinking: dict[str, str] | None = None


def parse_deep_decision(raw: str) -> DeepDecision | None:
    try:
        return DeepDecision.model_validate(_normalize_deep_payload(extract_json_object(raw)))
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
        self._provider = _normalize_provider(settings.deep_provider)

    @property
    def provider(self) -> str:
        return self._provider

    def set_provider(self, provider: str) -> None:
        self._provider = _normalize_provider(provider)

    def state(self) -> dict[str, object]:
        active = self._active_config()
        return {
            "provider": self._provider,
            "active_provider": active.provider,
            "active_base_url": active.base_url,
            "active_model": active.model,
            "local_base_url": self._settings.deep_base_url,
            "local_model": self._settings.deep_model,
            "deepseek_base_url": self._settings.deepseek_base_url,
            "deepseek_model": self._settings.deepseek_model,
            "deepseek_configured": bool(self._settings.deepseek_api_key.strip()),
        }

    async def health(self) -> bool:
        active = self._active_config()
        if active.provider == "deepseek" and not active.api_key:
            return False
        return await self._client.health(
            base_url=active.base_url,
            timeout_seconds=min(active.timeout_seconds, 2),
            api_key=active.api_key,
        )

    async def evaluate(self, payload: dict[str, Any]) -> DeepDecision | None:
        active = self._active_config()
        if active.provider == "deepseek" and not active.api_key:
            return None

        raw = await self._chat_once(active=active, system_prompt=DEEP_SYSTEM_PROMPT, payload=payload)
        if raw is None:
            return None
        decision = parse_deep_decision(raw)
        if decision is None:
            self._metrics.invalid_model_json += 1
            if active.provider == "deepseek":
                retry_config = DeepProviderConfig(
                    provider=active.provider,
                    base_url=active.base_url,
                    model=active.model,
                    timeout_seconds=active.timeout_seconds,
                    max_tokens=max(active.max_tokens, DEEPSEEK_RETRY_MIN_TOKENS),
                    temperature=0.0,
                    api_key=active.api_key,
                    json_mode=False,
                    thinking=active.thinking,
                )
                raw = await self._chat_once(
                    active=retry_config,
                    system_prompt=DEEP_SYSTEM_PROMPT + DEEP_JSON_REPAIR_SUFFIX,
                    payload=payload,
                )
                if raw is None:
                    return None
                decision = parse_deep_decision(raw)
                if decision is None:
                    self._metrics.invalid_model_json += 1
        return decision

    async def _chat_once(
        self,
        *,
        active: DeepProviderConfig,
        system_prompt: str,
        payload: dict[str, Any],
    ) -> str | None:
        started = time.perf_counter()
        self._metrics.deep_calls += 1
        try:
            return await self._client.chat(
                base_url=active.base_url,
                model=active.model,
                system_prompt=system_prompt,
                user_payload=payload,
                timeout_seconds=active.timeout_seconds,
                max_tokens=active.max_tokens,
                temperature=active.temperature,
                api_key=active.api_key,
                json_mode=active.json_mode,
                thinking=active.thinking,
            )
        except Exception:
            return None
        finally:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            self._metrics.deep_latency_ms.append(elapsed_ms)

    def _active_config(self) -> DeepProviderConfig:
        if self._provider == "deepseek":
            return DeepProviderConfig(
                provider="deepseek",
                base_url=self._settings.deepseek_base_url,
                model=self._settings.deepseek_model,
                timeout_seconds=self._settings.deep_timeout_seconds,
                max_tokens=self._settings.deep_max_tokens,
                temperature=self._settings.deep_temperature,
                api_key=self._settings.deepseek_api_key.strip() or None,
                json_mode=False,
                thinking={"type": "disabled"},
            )
        return DeepProviderConfig(
            provider="local",
            base_url=self._settings.deep_base_url,
            model=self._settings.deep_model,
            timeout_seconds=self._settings.deep_timeout_seconds,
            max_tokens=self._settings.deep_max_tokens,
            temperature=self._settings.deep_temperature,
        )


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


def _normalize_deep_payload(payload: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(payload)
    if "message" not in normalized:
        for alias in ("nudge", "answer", "response", "body"):
            if normalized.get(alias):
                normalized["message"] = normalized[alias]
                break

    should_push = normalized.get("should_push")
    if isinstance(should_push, str):
        normalized["should_push"] = should_push.strip().lower() in {"true", "yes", "1"}

    urgency = normalized.get("urgency")
    if isinstance(urgency, str):
        normalized["urgency"] = _normalize_urgency(urgency, bool(normalized.get("should_push")))

    category = str(normalized.get("category") or "none").strip().lower()
    category = {
        "answer": "fact_help",
        "direct answer": "direct_question",
        "direct-answer": "direct_question",
        "fact": "fact_help",
        "factual_answer": "fact_help",
        "general_knowledge": "fact_help",
        "technical_answer": "fact_help",
        "conceptual_answer": "fact_help",
        "comparison": "fact_help",
        "conceptual_comparison": "fact_help",
        "question": "direct_question",
        "correction_needed": "correction",
    }.get(category, category)
    if category not in VALID_CATEGORIES:
        category = "other" if normalized.get("should_push") else "none"
    normalized["category"] = category
    return normalized


def _normalize_urgency(raw: str, should_push: bool) -> int:
    value = raw.strip().lower()
    if value.isdigit():
        return int(value)
    if value in {"critical", "urgent", "highest"}:
        return 5
    if value == "high":
        return 4
    if value in {"medium", "normal", "moderate"}:
        return 3
    if value == "low":
        return 3 if should_push else 1
    return 0


def _normalize_provider(provider: str) -> str:
    normalized = provider.strip().lower()
    if normalized not in DEEP_PROVIDERS:
        return "local"
    return normalized
