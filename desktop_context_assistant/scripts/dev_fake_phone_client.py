#!/usr/bin/env python3
from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--device-id", default="phone-g1-main")
    args = parser.parse_args()

    headers = {"Authorization": f"Bearer {args.token}"}
    timeout = httpx.Timeout(35)
    async with httpx.AsyncClient(timeout=timeout) as client:
        samples = [
            "Yeah I got coffee and then walked over here.",
            "Glasses, what is the capital of Croatia?",
        ]
        for seq, text in enumerate(samples, start=1):
            now = datetime.now(UTC)
            payload = {
                "device_id": args.device_id,
                "session_id": "fake-phone",
                "chunk_id": str(uuid4()),
                "seq": seq,
                "started_at": (now - timedelta(seconds=4)).isoformat(),
                "ended_at": now.isoformat(),
                "text": text,
                "is_final": True,
                "confidence": 0.96,
                "source": "fake_phone",
                "speaker_label": None,
                "metadata": {},
            }
            response = await client.post(
                f"{args.base_url.rstrip('/')}/api/v1/transcript/chunk",
                json=payload,
                headers=headers,
            )
            print("ingest", response.status_code, response.text)
        response = await client.get(
            f"{args.base_url.rstrip('/')}/api/v1/pushes/next",
            params={"device_id": args.device_id, "timeout_seconds": 25},
            headers=headers,
        )
        print("push", response.status_code, response.text)


if __name__ == "__main__":
    asyncio.run(main())
