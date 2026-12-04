"""Étape 7 — Chat, réglages, persistance du tour et API dédiée (post-129fac8).

Chromium/settings (TestClient), rail/SSE acquis, commande unifiée + idempotence,
jetons dm_live_ (create/read/stream/cancel/download) sans élargissement SPA.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from uuid import UUID, uuid4

from starlette.testclient import TestClient

from double_miroir.adapters.http.app import create_app
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.service import ConversationService
from double_miroir.domain.errors import DomainError
from double_miroir.domain.states import RunState


def _svc(**kwargs) -> ConversationService:
    return ConversationService(
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        ),
        **kwargs,
    )


def _client():
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    svc = _svc()
    email = f"e7-{uuid4().hex[:8]}@localhost"
    acct, prof, session = svc.auth.register(
        email=email, display_name="E7", password="change-me-now"
    )
    svc.workspace.ensure_account_profile(acct, prof)
    return TestClient(create_app(svc)), svc, session, prof


def _mint(client: TestClient, session: str, **scopes) -> str:
    r = client.post(
        "/api/tokens",
        headers={"Authorization": f"Bearer {session}"},
        json={"name": "e7", "scopes": scopes or {"providers": ["mock-alpha"]}},
    )
    assert r.status_code == 201, r.text
    return r.json()["secret"]


def _wait_turn(client, headers, turn_id, *, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f"/v1/turns/{turn_id}?wait=1", headers=headers)
        assert r.status_code == 200
        if r.json().get("state") in {s.value for s in RunState} and r.json()[
            "state"
        ] in {
            "COMPLETE",
            "FAILED",
            "CANCELLED",
            "BUDGET_EXCEEDED",
            "OUTPUT_LIMITED",
            "REFUSED",
        }:
            return r.json()
        time.sleep(0.05)
    return client.get(f"/v1/turns/{turn_id}", headers=headers).json()


def test_v1_turns_rejects_session_and_api_token_cannot_widen_spa():
    client, _svc, session, _prof = _client()
    sess = {"Authorization": f"Bearer {session}"}
    r = client.post(
        "/v1/turns",
        headers=sess,
        json={"content": "nope", "provider": "mock-alpha"},
    )
    assert r.status_code == 403
    assert "API token" in r.json()["error"]

    secret = _mint(client, session)
    api = {"Authorization": f"Bearer {secret}"}
    # Historical SPA routes refuse dm_live_ (no privilege widening).
    r = client.get("/conversations", headers=api)
    assert r.status_code == 403
    assert "historical" in r.json()["error"].lower() or "spa" in r.json()["error"].lower()
    r = client.post(
        "/conversations",
        headers=api,
        json={"title": "widen"},
    )
    assert r.status_code == 403


def test_zero_to_one_connection_settings_then_chat_stream():
    """Réglages → une connexion → envoi + SSE (preuve HTTP du parcours Chromium)."""
    client, svc, session, prof = _client()
    headers = {"Authorization": f"Bearer {session}"}
    # Zéro connexion live déclarée côté catalogue (mock packs still listed).
    r = client.get("/providers", headers=headers)
    assert r.status_code == 200
    # Ajout connexion serveur (clé chiffrée, jamais en clair public).
    r = client.post(
        "/connections",
        headers=headers,
        json={
            "label": "A",
            "kind": "openai-compatible",
            "base_url": "https://example.invalid/v1",
            "api_key": "sk-server-secret-a",
            "models": ["demo-a"],
        },
    )
    assert r.status_code in {200, 201}, r.text
    conn = r.json().get("connection") or r.json()
    assert "sk-server" not in str(conn)
    assert conn.get("id")
    # Chat stream via SPA messages + run events.
    conv = svc.create_conversation(profile_id=prof.id)
    r = client.post(
        f"/conversations/{conv.id}/messages",
        headers=headers,
        json={
            "content": "ping settings",
            "provider": "mock-alpha",
            "effort": "auto",
            "max_output_tokens": 128,
            "idempotency_key": f"e7-set-{uuid4().hex[:8]}",
        },
    )
    assert r.status_code == 201, r.text
    run_id = r.json()["run"]["id"]
    r = client.get(f"/runs/{run_id}/events", headers=headers)
    assert r.status_code == 200
    assert "text/event-stream" in r.headers.get("content-type", "")


def test_composer_draft_helpers_present_in_app_js():
    js = Path("src/double_miroir/adapters/http/static/app.js").read_text()
    assert "dm_composer_draft_" in js
    assert "saveComposerDraft" in js
    assert "restoreComposerDraft" in js
    assert "btn-cancel-run" in Path(
        "src/double_miroir/adapters/http/static/index.html"
    ).read_text()
    assert "chat-empty-providers" in Path(
        "src/double_miroir/adapters/http/static/index.html"
    ).read_text()


def test_v1_cancel_and_events_recheck_scope():
    client, svc, session, _prof = _client()
    secret = _mint(client, session, providers=["mock-alpha"])
    headers = {"Authorization": f"Bearer {secret}"}
    r = client.post(
        "/v1/turns",
        headers=headers,
        json={"content": "slow cancel", "provider": "mock-alpha"},
    )
    assert r.status_code == 201, r.text
    turn_id = r.json()["turn_id"]
    # Events OK with creating token.
    r = client.get(f"/v1/turns/{turn_id}/events", headers=headers)
    assert r.status_code == 200
    # Cancel mid-flight.
    r = client.post(f"/v1/turns/{turn_id}/cancel", headers=headers)
    assert r.status_code == 200, r.text
    body = _wait_turn(client, headers, turn_id)
    assert body["state"] in {"CANCELLED", "COMPLETE", "OUTPUT_LIMITED", "REFUSED"}

    # Second token with incompatible provider scope cannot read events.
    other = _mint(client, session, providers=["openai"])
    r = client.get(
        f"/v1/turns/{turn_id}/events",
        headers={"Authorization": f"Bearer {other}"},
    )
    assert r.status_code == 403


def test_v1_download_turn_file_scoped():
    client, svc, session, prof = _client()
    sess = {"Authorization": f"Bearer {session}"}
    r = client.post(
        "/attachments",
        headers=sess,
        files={"file": ("note.txt", b"payload-e7-download", "text/plain")},
    )
    assert r.status_code == 201
    att_id = (r.json().get("attachment") or r.json())["id"]
    secret = _mint(client, session, providers=["mock-alpha"])
    headers = {"Authorization": f"Bearer {secret}"}
    r = client.post(
        "/v1/turns",
        headers=headers,
        json={
            "content": "with file",
            "provider": "mock-alpha",
            "attachment_ids": [att_id],
        },
    )
    assert r.status_code == 201, r.text
    turn_id = r.json()["turn_id"]
    body = _wait_turn(client, headers, turn_id)
    files = (body.get("result") or {}).get("files") or []
    assert files
    assert files[0].get("download_url")
    r = client.get(
        f"/v1/turns/{turn_id}/files/{att_id}/download",
        headers=headers,
    )
    assert r.status_code == 200
    assert r.content == b"payload-e7-download"
    # Historical download path rejects API token.
    r = client.get(f"/attachments/{att_id}/download", headers=headers)
    assert r.status_code == 403


def test_http_edit_idempotency_conflict():
    client, svc, session, prof = _client()
    headers = {"Authorization": f"Bearer {session}"}
    conv = svc.create_conversation(profile_id=prof.id)
    r = client.post(
        f"/conversations/{conv.id}/messages",
        headers=headers,
        json={
            "content": "original",
            "provider": "mock-alpha",
            "idempotency_key": "e7-edit-shared",
        },
    )
    assert r.status_code == 201
    msg_id = r.json()["user_message"]["id"]
    run_id = r.json()["run"]["id"]
    list(svc.stream_run(UUID(run_id)))
    # Same key + different content on edit → conflict.
    r = client.post(
        f"/conversations/{conv.id}/messages/{msg_id}/edit",
        headers={**headers, "Idempotency-Key": "e7-edit-shared"},
        json={"content": "edited different", "provider": "mock-alpha"},
    )
    assert r.status_code == 400
    assert "idempotency" in r.json()["error"].lower()


def test_storage_failure_between_writes_hides_orphan_message():
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email="orphan-e7@ex.com", display_name="O")
    conv = svc.create_conversation(profile_id=profile.id)
    real_create = svc.orchestrator.create_run

    def boom(*a, **k):
        raise RuntimeError("simulated store failure after message")

    svc.orchestrator.create_run = boom  # type: ignore[method-assign]
    with __import__("pytest").raises(RuntimeError, match="simulated store"):
        svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content="should not linger",
            provider="mock-alpha",
        )
    svc.orchestrator.create_run = real_create  # type: ignore[method-assign]
    visible = svc.list_messages(conv.id, actor=profile.id)
    assert visible == []


def test_script_v1_turns_client_self_test():
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "scripts/v1_turns_client.py", "--self-test"],
        cwd=str(Path(__file__).resolve().parents[1]),
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": "src", "DM_ALLOW_PLAIN_PASSWORD": "1"},
        timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
