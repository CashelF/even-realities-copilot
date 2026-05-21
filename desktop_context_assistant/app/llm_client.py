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
    ) -> str: ...

    async def health(self, *, base_url: str, timeout_seconds: float) -> bool: ...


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
    ) -> str:
        url = f"{base_url.rstrip('/')}/chat/completions"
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
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
            data = response.json()
        return data["choices"][0]["message"]["content"]

    async def health(self, *, base_url: str, timeout_seconds: float) -> bool:
        try:
            async with httpx.AsyncClient(timeout=timeout_seconds) as client:
                response = await client.get(f"{base_url.rstrip('/')}/models")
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
    ) -> str:
        self.calls.append(
            {
                "base_url": base_url,
                "model": model,
                "system_prompt": system_prompt,
                "user_payload": user_payload,
            }
        )
        if not self.responses:
            return "{}"
        response = self.responses[min(self._index, len(self.responses) - 1)]
        self._index += 1
        return response

    async def health(self, *, base_url: str, timeout_seconds: float) -> bool:
        return self.healthy
