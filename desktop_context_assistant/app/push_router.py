from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from datetime import timedelta
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from .config import Settings
from .metrics import Metrics
from .models import PushAck, PushMessage, utc_now


FACT_RESPONSE_CATEGORIES = {"direct_question", "fact_help", "correction"}


class PushRouter:
    def __init__(self, *, settings: Settings, metrics: Metrics) -> None:
        self._settings = settings
        self._metrics = metrics
        self._connected: dict[str, WebSocket] = {}
        self._queues: dict[str, deque[PushMessage]] = defaultdict(deque)
        self._conditions: dict[str, asyncio.Condition] = defaultdict(asyncio.Condition)
        self._recent_pushes: deque[PushMessage] = deque(maxlen=50)
        self._last_ack: dict[str, PushAck] = {}

    @property
    def active_phone_connections(self) -> int:
        return len(self._connected)

    @property
    def recent_pushes(self) -> list[PushMessage]:
        return list(self._recent_pushes)

    @property
    def recent_effective_pushes(self) -> list[PushMessage]:
        return [push for push in self._recent_pushes if not self._push_was_not_displayed(push)]

    @property
    def last_push(self) -> PushMessage | None:
        return self._recent_pushes[-1] if self._recent_pushes else None

    @property
    def last_effective_push(self) -> PushMessage | None:
        pushes = self.recent_effective_pushes
        return pushes[-1] if pushes else None

    def time_since_last_push_seconds(self) -> int | None:
        last = self.last_effective_push
        if last is None:
            return None
        return int((utc_now() - last.created_at).total_seconds())

    def validate_push_allowed(self, push: PushMessage) -> tuple[bool, str]:
        now = utc_now()
        last = self.last_effective_push
        if last is not None:
            elapsed = (now - last.created_at).total_seconds()
            cooldown = self._settings.default_push_cooldown_seconds
            if (
                push.urgency < 5
                and elapsed < cooldown
                and not _fresh_fact_response(push, last)
            ):
                self._metrics.cooldown_suppressions += 1
                return False, "cooldown"
            if (
                push.urgency < 5
                and last.category == push.category
                and _rough_topic(last.body) == _rough_topic(push.body)
            ):
                return False, "repeat_topic"
        window_start = now - timedelta(minutes=10)
        pushes_in_window = [
            item
            for item in self._recent_pushes
            if item.created_at >= window_start and item.urgency < 5
        ]
        if (
            push.urgency < 5
            and push.category not in FACT_RESPONSE_CATEGORIES
            and len(pushes_in_window) >= self._settings.max_pushes_per_10_minutes
        ):
            return False, "max_pushes_per_window"
        return True, "ok"

    def _push_was_not_displayed(self, push: PushMessage) -> bool:
        ack = self._last_ack.get(push.push_id)
        return ack is not None and ack.status in {"dismissed", "failed", "expired"}

    async def enqueue(self, device_id: str, push: PushMessage) -> tuple[bool, str]:
        allowed, reason = self.validate_push_allowed(push)
        if not allowed:
            self._metrics.pushes_suppressed += 1
            return False, reason
        self._recent_pushes.append(push)
        websocket = self._connected.get(device_id)
        if websocket is not None:
            try:
                await websocket.send_json(push.event())
                self._metrics.pushes_sent += 1
                return True, "sent_ws"
            except Exception:
                self._connected.pop(device_id, None)
                self._queues[device_id].append(push)
        else:
            self._queues[device_id].append(push)
        async with self._conditions[device_id]:
            self._conditions[device_id].notify_all()
        return True, "queued"

    async def websocket_loop(self, device_id: str, websocket: WebSocket) -> None:
        self._metrics.websocket_reconnects += 1
        self._connected[device_id] = websocket
        try:
            await self._flush_queue(device_id)
            while True:
                raw = await websocket.receive_json()
                if raw.get("type") == "push_ack":
                    try:
                        ack = PushAck.model_validate(raw)
                        self._last_ack[ack.push_id] = ack
                    except ValidationError:
                        continue
        except WebSocketDisconnect:
            pass
        finally:
            if self._connected.get(device_id) is websocket:
                self._connected.pop(device_id, None)

    async def next_push(self, device_id: str, timeout_seconds: float) -> PushMessage | None:
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while True:
            push = self._pop_next_unexpired(device_id)
            if push is not None:
                self._metrics.pushes_sent += 1
                return push
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return None
            async with self._conditions[device_id]:
                try:
                    await asyncio.wait_for(self._conditions[device_id].wait(), timeout=remaining)
                except TimeoutError:
                    return None

    async def _flush_queue(self, device_id: str) -> None:
        websocket = self._connected.get(device_id)
        if websocket is None:
            return
        while True:
            push = self._pop_next_unexpired(device_id)
            if push is None:
                return
            await websocket.send_json(push.event())
            self._metrics.pushes_sent += 1

    def _pop_next_unexpired(self, device_id: str) -> PushMessage | None:
        queue = self._queues[device_id]
        while queue:
            push = queue.popleft()
            if not push.is_expired():
                return push
        return None

    def state(self) -> dict[str, Any]:
        return {
            "active_phone_connections": self.active_phone_connections,
            "last_push": self.last_push.model_dump(mode="json") if self.last_push else None,
            "recent_pushes": [
                push.model_dump(mode="json", exclude={"internal_reason"})
                for push in list(self._recent_pushes)[-10:]
            ],
            "pending_queues": {device_id: len(queue) for device_id, queue in self._queues.items()},
            "last_ack": {
                key: value.model_dump(mode="json") for key, value in self._last_ack.items()
            },
        }


def _rough_topic(text: str) -> str:
    words = [word.lower() for word in text.split() if len(word) > 3]
    return " ".join(words[:6])


def _fresh_fact_response(push: PushMessage, last: PushMessage) -> bool:
    if push.category not in FACT_RESPONSE_CATEGORIES:
        return False
    return _rough_topic(push.body) != _rough_topic(last.body)
