#!/usr/bin/env python3
"""Executable example: /v1/turns with an application API token (no cookie).

Usage:
  export DM_BASE_URL=http://127.0.0.1:8080
  export DM_API_TOKEN=dm_live_...   # from POST /api/tokens (session required once)
  python scripts/v1_turns_client.py "explique les checkpoints"

Or bootstrap against an in-process app (self-test):
  python scripts/v1_turns_client.py --self-test
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any


def _req(
    method: str,
    url: str,
    *,
    token: str,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any] | str]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw


def run_turn(base: str, token: str, content: str) -> int:
    status, payload = _req(
        "POST",
        f"{base.rstrip('/')}/v1/turns",
        token=token,
        body={
            "content": content,
            "provider": os.environ.get("DM_PROVIDER", "mock-alpha"),
            "effort": os.environ.get("DM_EFFORT", "auto"),
            "idempotency_key": os.environ.get("DM_IDEMPOTENCY_KEY"),
        },
    )
    print("POST /v1/turns →", status)
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    if status >= 400 or not isinstance(payload, dict):
        return 1
    turn_id = payload["turn_id"]
    # Replayable SSE (drain once).
    status_sse, _ = _req(
        "GET",
        f"{base.rstrip('/')}/v1/turns/{turn_id}/events",
        token=token,
    )
    print("GET /v1/turns/{id}/events →", status_sse)
    status, result = _req(
        "GET",
        f"{base.rstrip('/')}/v1/turns/{turn_id}?wait=1",
        token=token,
    )
    print("GET /v1/turns/{id}?wait=1 →", status)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if status < 400 else 1


def self_test() -> int:
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    from double_miroir.adapters.http import create_app
    from double_miroir.app.conversation import ConversationService
    from starlette.testclient import TestClient

    svc = ConversationService()
    acct, prof = svc.auth.seed_admin(
        email="client@localhost", password="change-me-now", display_name="Client"
    )
    svc.workspace.ensure_account_profile(acct, prof)
    _a, _p, session = svc.auth.login(email="client@localhost", password="change-me-now")
    client = TestClient(create_app(svc))
    r = client.post(
        "/api/tokens",
        headers={"Authorization": f"Bearer {session}"},
        json={"name": "example"},
    )
    secret = r.json()["secret"]
    print("minted api token prefix:", secret[:12], "fingerprint:", r.json()["fingerprint"])
    r = client.post(
        "/v1/turns",
        headers={"Authorization": f"Bearer {secret}"},
        json={"content": "hello from v1 client", "provider": "mock-alpha"},
    )
    print("create turn:", r.status_code, r.json().get("turn_id"))
    turn_id = r.json()["turn_id"]
    r = client.get(
        f"/v1/turns/{turn_id}/events",
        headers={"Authorization": f"Bearer {secret}"},
    )
    print("sse:", r.status_code, r.headers.get("content-type"))
    r = client.get(
        f"/v1/turns/{turn_id}?wait=1",
        headers={"Authorization": f"Bearer {secret}"},
    )
    print("result text:", (r.json().get("result") or {}).get("text"))
    return 0 if r.status_code == 200 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Double-Miroir /v1/turns client (no cookie)")
    parser.add_argument("content", nargs="?", default="ping")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    base = os.environ.get("DM_BASE_URL", "http://127.0.0.1:8080")
    token = os.environ.get("DM_API_TOKEN", "").strip()
    if not token:
        print("Set DM_API_TOKEN (dm_live_…) or use --self-test", file=sys.stderr)
        return 2
    return run_turn(base, token, args.content)


if __name__ == "__main__":
    raise SystemExit(main())
