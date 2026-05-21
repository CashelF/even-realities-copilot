import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx

from app.config import Settings
from app.llm_client import ScriptedLLMClient
from app.main import build_app


def _settings() -> Settings:
    return Settings(
        auth_token="test",
        deep_evaluation_interval_seconds=0,
        deep_silence_evaluation_seconds=0,
    )


def _payload(text: str, seq: int = 1):
    now = datetime.now(UTC)
    return {
        "device_id": "phone-g1-main",
        "session_id": "test",
        "chunk_id": str(uuid4()),
        "seq": seq,
        "started_at": (now - timedelta(seconds=3)).isoformat(),
        "ended_at": now.isoformat(),
        "text": text,
        "is_final": True,
        "confidence": 0.95,
        "source": "test",
        "speaker_label": None,
        "metadata": {},
    }


async def test_direct_question_pushes_from_fake_deep():
    deep = ScriptedLLMClient(
        [
            '{"should_push": true, "urgency": 4, "category": "direct_question", '
            '"reason": "transcript answers question", "message": "Restaurant was Nami Nori."}'
        ]
    )
    app = build_app(
        settings=_settings(),
        deep_client=deep,
        start_background=True,
    )
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/api/v1/transcript/chunk",
                json=_payload(
                    "Earlier Sarah said the restaurant was Nami Nori. "
                    "Cashel, what was the name of that restaurant Sarah mentioned?"
                ),
                headers={"Authorization": "Bearer test"},
            )
            assert response.status_code == 200
            assert response.json()["queued_for_gate"] is True
            await asyncio.sleep(0.05)
            push = await client.get(
                "/api/v1/pushes/next",
                params={"device_id": "phone-g1-main", "timeout_seconds": 0.1},
                headers={"Authorization": "Bearer test"},
            )
            assert push.status_code == 200
            body = push.json()["push"]["body"]
            assert "Nami Nori" in body
            assert deep.calls[0]["user_payload"]["new_transcript_since_last_evaluation"]


async def test_ambient_small_talk_calls_deep_but_no_push():
    deep = ScriptedLLMClient(
        [
            '{"should_push": false, "urgency": 0, "category": "none", '
            '"reason": "ambient small talk", "message": null}'
        ]
    )
    app = build_app(
        settings=_settings(),
        deep_client=deep,
        start_background=True,
    )
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/api/v1/transcript/chunk",
                json=_payload("Yeah I got coffee and then walked over here."),
                headers={"Authorization": "Bearer test"},
            )
            assert response.status_code == 200
            assert response.json()["queued_for_gate"] is True
            await asyncio.sleep(0.05)
            push = await client.get(
                "/api/v1/pushes/next",
                params={"device_id": "phone-g1-main", "timeout_seconds": 0.1},
                headers={"Authorization": "Bearer test"},
            )
            assert push.json() == {"type": "none"}
            assert len(deep.calls) == 1


async def test_fact_question_can_answer_without_transcript_grounding():
    deep = ScriptedLLMClient(
        [
            '{"should_push": true, "urgency": 3, "category": "fact_help", '
            '"reason": "direct factual question", '
            '"message": "The capital of Croatia is Zagreb."}'
        ]
    )
    app = build_app(
        settings=_settings(),
        deep_client=deep,
        start_background=True,
    )
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/api/v1/transcript/chunk",
                json=_payload("Glasses, what is the capital of Croatia?"),
                headers={"Authorization": "Bearer test"},
            )
            assert response.status_code == 200
            await asyncio.sleep(0.05)
            push = await client.get(
                "/api/v1/pushes/next",
                params={"device_id": "phone-g1-main", "timeout_seconds": 0.1},
                headers={"Authorization": "Bearer test"},
            )
            assert push.status_code == 200
            assert push.json()["push"]["body"] == "The capital of Croatia is Zagreb."


async def test_ungrounded_name_push_is_suppressed():
    deep = ScriptedLLMClient(
        [
            '{"should_push": true, "urgency": 3, "category": "name_context", '
            '"reason": "hallucinated answer", "message": "Sarah mentioned Sushi Zanmai."}'
        ]
    )
    app = build_app(
        settings=_settings(),
        deep_client=deep,
        start_background=True,
    )
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/api/v1/transcript/chunk",
                json=_payload("Cashel, what was the name of that restaurant Sarah mentioned?"),
                headers={"Authorization": "Bearer test"},
            )
            assert response.status_code == 200
            await asyncio.sleep(0.05)
            push = await client.get(
                "/api/v1/pushes/next",
                params={"device_id": "phone-g1-main", "timeout_seconds": 0.1},
                headers={"Authorization": "Bearer test"},
            )
            assert push.json() == {"type": "none"}
            state = await client.get("/api/v1/state", headers={"Authorization": "Bearer test"})
            assert state.json()["metrics"]["pushes_suppressed"] == 1


async def test_correction_pushes_without_proper_noun_grounding():
    deep = ScriptedLLMClient(
        [
            '{"should_push": true, "urgency": 4, "category": "correction", '
            '"reason": "factual correction", '
            '"message": "BTW, a common year has 365 days."}'
        ]
    )
    app = build_app(
        settings=_settings(),
        deep_client=deep,
        start_background=True,
    )
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/api/v1/transcript/chunk",
                json=_payload("I think there are 356 days in a year.", seq=2),
                headers={"Authorization": "Bearer test"},
            )
            assert response.status_code == 200
            await asyncio.sleep(0.05)
            push = await client.get(
                "/api/v1/pushes/next",
                params={"device_id": "phone-g1-main", "timeout_seconds": 0.1},
                headers={"Authorization": "Bearer test"},
            )
            assert push.status_code == 200
            assert push.json()["push"]["body"] == "BTW, a common year has 365 days."


async def test_split_question_waits_for_next_chunk_before_deep_call():
    deep = ScriptedLLMClient(
        [
            '{"should_push": true, "urgency": 3, "category": "direct_question", '
            '"reason": "complete split question", '
            '"message": "The capital of Estonia is Tallinn."}'
        ]
    )
    settings = Settings(
        auth_token="test",
        deep_evaluation_interval_seconds=0,
        deep_silence_evaluation_seconds=0,
        deep_incomplete_grace_seconds=1,
        deep_incomplete_max_wait_seconds=2,
    )
    app = build_app(
        settings=settings,
        deep_client=deep,
        start_background=True,
    )
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first = await client.post(
                "/api/v1/transcript/chunk",
                json=_payload("Glasses, what is the capital of", seq=10),
                headers={"Authorization": "Bearer test"},
            )
            assert first.status_code == 200
            await asyncio.sleep(0.2)
            assert deep.calls == []

            second = await client.post(
                "/api/v1/transcript/chunk",
                json=_payload("Estonia?", seq=11),
                headers={"Authorization": "Bearer test"},
            )
            assert second.status_code == 200
            for _ in range(20):
                if deep.calls:
                    break
                await asyncio.sleep(0.1)
            assert len(deep.calls) == 1
            payload = deep.calls[0]["user_payload"]
            assert payload["new_transcript_since_last_evaluation"] == (
                "Glasses, what is the capital of Estonia?"
            )
