#!/usr/bin/env python3
"""Bounded OpenAI live smoke — one short completion, no secrets logged."""

from __future__ import annotations

import os
import sys


def main() -> int:
    key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    print(f"openai_key_present={bool(key)}")
    if not key:
        print("smoke_openai=not_executed_no_key")
        return 1

    import httpx

    url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1/chat/completions")
    model = os.environ.get("DM_LIVE_OPENAI_MODEL", "gpt-4o-mini")
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    body = {
        "model": model,
        "messages": [{"role": "user", "content": "Reply with one word: pong"}],
        "max_tokens": 8,
        "temperature": 0,
    }
    try:
        with httpx.Client(timeout=45.0) as client:
            r = client.post(url, headers=headers, json=body)
        print(f"http_status={r.status_code}")
        if r.status_code >= 400:
            print(f"smoke_openai=fail_http_{r.status_code}")
            return 1
        data = r.json()
        text = (
            ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        ).strip()
        usage = data.get("usage") or {}
        print(f"chat_chars={len(text)} chat_preview={text[:40]!r}")
        print(f"usage_total_tokens={usage.get('total_tokens')}")
        ok = bool(text)
        print(f"smoke_openai={'ok' if ok else 'fail_empty'}")
        return 0 if ok else 1
    except Exception as exc:  # noqa: BLE001 — never print key
        print(f"smoke_openai=fail_{type(exc).__name__}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
