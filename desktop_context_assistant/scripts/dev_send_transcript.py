#!/usr/bin/env python3
from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--text", required=True)
    parser.add_argument("--device-id", default="phone-g1-main")
    args = parser.parse_args()

    now = datetime.now(UTC)
    payload = {
        "device_id": args.device_id,
        "session_id": "dev",
        "chunk_id": str(uuid4()),
        "seq": int(now.timestamp()),
        "started_at": (now - timedelta(seconds=5)).isoformat(),
        "ended_at": now.isoformat(),
        "text": args.text,
        "is_final": True,
        "confidence": 0.95,
        "source": "dev_script",
        "speaker_label": None,
        "metadata": {},
    }
    response = httpx.post(
        f"{args.base_url.rstrip('/')}/api/v1/transcript/chunk",
        json=payload,
        headers={"Authorization": f"Bearer {args.token}"},
        timeout=10,
    )
    print(response.status_code)
    print(response.text)


if __name__ == "__main__":
    main()

