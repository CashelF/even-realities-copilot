#!/usr/bin/env python3
from __future__ import annotations

import argparse
import mimetypes
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx


def main() -> None:
    parser = argparse.ArgumentParser(description="Send one audio chunk to the context backend")
    parser.add_argument("--base-url", default="http://127.0.0.1:8765")
    parser.add_argument("--token", required=True)
    parser.add_argument("--audio", required=True, type=Path)
    parser.add_argument("--device-id", default="phone-g1-main")
    parser.add_argument("--chunk-id", default="")
    parser.add_argument("--seq", type=int, default=1)
    parser.add_argument("--duration-seconds", type=float, default=15)
    args = parser.parse_args()

    audio_path: Path = args.audio
    now = datetime.now(UTC)
    content_type = mimetypes.guess_type(audio_path.name)[0] or "application/octet-stream"
    with audio_path.open("rb") as handle:
        response = httpx.post(
            f"{args.base_url.rstrip('/')}/api/v1/transcript/audio",
            headers={"Authorization": f"Bearer {args.token}"},
            data={
                "device_id": args.device_id,
                "chunk_id": args.chunk_id or str(uuid4()),
                "seq": str(args.seq),
                "started_at": (now - timedelta(seconds=args.duration_seconds)).isoformat(),
                "ended_at": now.isoformat(),
                "metadata": '{"active_display_state":"idle","source":"dev_send_audio"}',
            },
            files={"audio": (audio_path.name, handle, content_type)},
            timeout=120,
        )
    print(response.status_code)
    print(response.text)


if __name__ == "__main__":
    main()
