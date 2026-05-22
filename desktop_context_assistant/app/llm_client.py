from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import httpx


class LLMClient(Protocol):
    async def chat(
        self,
        *,
        base_url: str,
        model: str,
        system_prompt: str,
        user_payload: dict[str, Any],
        timeout_seconds: float,
        max_tokens: int,
        temperature: float,
        api_key: str | None = None,
        json_mode: bool = False,
        thinking: dict[str, Any] | None = None,
    ) -> str: ...

    async def health(
        self,
        *,
        base_url: str,
        timeout_seconds: float,
        api_key: str | None = None,
    ) -> bool: ...


class OpenAICompatibleClient:
    async def chat(
        self,
        *,
        base_url: str,
        model: str,
        system_prompt: str,
        user_payload: dict[str, Any],
        timeout_seconds: float,
        max_tokens: int,
        temperature: float,
        api_key: str | None = None,
        json_mode: bool = False,
        thinking: dict[str, Any] | None = None,
    ) -> str:
        url = f"{base_url.rstrip('/')}/chat/completions"
        headers = _auth_headers(api_key)
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": json.dumps(
                        user_payload,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                },
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if thinking is not None:
            payload["thinking"] = thinking
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            response = await client.post(url, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()
        message = data["choices"][0]["message"]
        return message.get("content") or ""

    async def health(
        self,
        *,
        base_url: str,
        timeout_seconds: float,
        api_key: str | None = None,
    ) -> bool:
        try:
            headers = _auth_headers(api_key)
            async with httpx.AsyncClient(timeout=timeout_seconds) as client:
                response = await client.get(f"{base_url.rstrip('/')}/models", headers=headers)
            return response.status_code < 500
        except Exception:
            return False


@dataclass
class ScriptedLLMClient:
    responses: Sequence[str]
    healthy: bool = True

    def __post_init__(self) -> None:
        self._index = 0
        self.calls: list[dict[str, Any]] = []

    async def chat(
        self,
        *,
        base_url: str,
        model: str,
        system_prompt: str,
        user_payload: dict[str, Any],
        timeout_seconds: float,
        max_tokens: int,
        temperature: float,
        api_key: str | None = None,
        json_mode: bool = False,
        thinking: dict[str, Any] | None = None,
    ) -> str:
        self.calls.append(
            {
                "base_url": base_url,
                "model": model,
                "system_prompt": system_prompt,
                "user_payload": user_payload,
                "api_key": api_key,
                "json_mode": json_mode,
                "thinking": thinking,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "timeout_seconds": timeout_seconds,
            }
        )
        if not self.responses:
            return "{}"
        response = self.responses[min(self._index, len(self.responses) - 1)]
        self._index += 1
        return response

    async def health(
        self,
        *,
        base_url: str,
        timeout_seconds: float,
        api_key: str | None = None,
    ) -> bool:
        return self.healthy


def _auth_headers(api_key: str | None) -> dict[str, str]:
    if not api_key:
        return {}
    return {"Authorization": f"Bearer {api_key}"}
