from __future__ import annotations

import argparse
import asyncio
import time

from app.config import Settings
from app.deep_service import DeepService
from app.llm_client import OpenAICompatibleClient
from app.metrics import Metrics


def _payload(question: str) -> dict[str, object]:
    return {
        "user_name": "Cashel",
        "last_pushes": [],
        "time_since_last_push_seconds": 999,
        "active_display_state": "idle",
        "settings": {
            "push_cooldown_seconds": 90,
            "minimum_urgency": 3,
            "preferred_push_chars": 220,
            "max_push_chars": 500,
        },
        "style": "quiet smart-glasses fact or correction nudge",
        "recent_transcript": question,
        "new_transcript_since_last_evaluation": question,
    }


async def bench_provider(provider: str, payload: dict[str, object], runs: int) -> None:
    settings = Settings(deep_provider=provider)
    metrics = Metrics()
    service = DeepService(settings=settings, client=OpenAICompatibleClient(), metrics=metrics)
    print(f"{provider}_state={service.state()}")
    for index in range(runs):
        started = time.perf_counter()
        decision = await service.evaluate(payload)
        elapsed = time.perf_counter() - started
        message = decision.message if decision is not None else None
        print(f"{provider}_run_{index}_seconds={elapsed:.3f} message={message!r}")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--question",
        default="glasses what is the capital of Estonia?",
    )
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument(
        "--providers",
        nargs="+",
        default=["deepseek", "local"],
        choices=["deepseek", "local"],
    )
    args = parser.parse_args()
    payload = _payload(args.question)
    for provider in args.providers:
        await bench_provider(provider, payload, args.runs)


if __name__ == "__main__":
    asyncio.run(main())
