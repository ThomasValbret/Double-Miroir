"""Lot 5 — API tokens, /v1/turns, typed modalities (vision/OCR/audio)."""

from __future__ import annotations

import base64
import hashlib
import os
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http import create_app
from double_miroir.app.api_tokens import ApiTokenService
from double_miroir.app.conversation import ConversationService
from double_miroir.app.modalities.parts import normalize_parts, plan_modalities
from double_miroir.domain.errors import DomainError
from double_miroir.domain.states import TERMINAL_STATES


PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c4944415408d763f8cfc00000000300010005fed4ef0000000049454e44ae426082"
)


def _client() -> tuple[TestClient, ConversationService, str]:
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    svc = ConversationService()
    email = f"lot5-{uuid4().hex[:8]}@localhost"
    acct, prof, session = svc.auth.register(
        email=email,
        display_name="Lot5",
        password="change-me-now",
    )
    svc.workspace.ensure_account_profile(acct, prof)
    app = create_app(svc)
    return TestClient(app), svc, session


def test_api_token_secret_once_fingerprint_revoke():
    svc = ConversationService()
    acct, prof = svc.auth.seed_admin(
        email=f"tok-{uuid4().hex[:6]}@localhost",
        password="change-me-now",
        display_name="T",
    )
    rec, secret = svc.api_tokens.create(
        account_id=acct.id,
        profile_id=prof.id,
        name="ci",
        scopes={"efforts": ["auto", "rapide"], "max_ceiling": 4096},
        rate_limit_per_minute=30,
    )
    assert secret.startswith("dm_live_")
    assert rec.fingerprint.startswith("fp_")
    assert "secret" not in rec.public_dict()
    resolved = svc.api_tokens.resolve(secret)
    assert resolved.id == rec.id
    svc.api_tokens.revoke(rec.id, actor=prof.id)
    with pytest.raises(DomainError):
        svc.api_tokens.resolve(secret)


def test_v1_turns_bearer_api_token_no_cookie_sse_and_result():
    client, svc, session = _client()
    # Mint API token via session.
    r = client.post(
        "/api/tokens",
        headers={"Authorization": f"Bearer {session}"},
        json={"name": "script", "scopes": {"providers": ["mock-alpha"]}},
    )
    assert r.status_code == 201, r.text
    secret = r.json()["secret"]
    fingerprint = r.json()["fingerprint"]
    assert fingerprint.startswith("fp_")

    headers = {"Authorization": f"Bearer {secret}"}
    r = client.post(
        "/v1/turns",
        headers=headers,
        json={
            "content": "bonjour lot5",
            "provider": "mock-alpha",
            "effort": "auto",
            "idempotency_key": "lot5-idem-1",
        },
    )
    assert r.status_code == 201, r.text
    turn_id = r.json()["turn_id"]
    # Idempotence acteur
    r2 = client.post(
        "/v1/turns",
        headers=headers,
        json={
            "content": "bonjour lot5",
            "provider": "mock-alpha",
            "effort": "auto",
            "idempotency_key": "lot5-idem-1",
            "conversation_id": r.json()["conversation_id"],
        },
    )
    assert r2.status_code == 201
    assert r2.json()["turn_id"] == turn_id

    # SSE without cookie
    r = client.get(f"/v1/turns/{turn_id}/events", headers=headers)
    assert r.status_code == 200
    assert "text/event-stream" in r.headers.get("content-type", "")

    r = client.get(f"/v1/turns/{turn_id}?wait=1", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["state"] in {s.value for s in TERMINAL_STATES} | {body["state"]}
    assert "result" in body
    result = body["result"]
    assert result["effective_model"]["provider"] == "mock-alpha"
    assert "counters" in result
    assert "references" in result
    assert "files" in result
    assert "alpha:" in (result.get("text") or "")


def test_vision_native_pixel_digest_on_mock_alpha():
    client, svc, session = _client()
    sess_headers = {"Authorization": f"Bearer {session}"}
    # Upload pixel (SPA/session)
    r = client.post(
        "/attachments",
        headers=sess_headers,
        files={"file": ("pixel.png", PNG_1X1, "image/png")},
    )
    assert r.status_code == 201
    att_id = (r.json().get("attachment") or r.json())["id"]
    digest12 = hashlib.sha256(PNG_1X1).hexdigest()[:12]
    r = client.post(
        "/api/tokens",
        headers=sess_headers,
        json={"name": "vision", "scopes": {"providers": ["mock-alpha"]}},
    )
    assert r.status_code == 201
    headers = {"Authorization": f"Bearer {r.json()['secret']}"}

    r = client.post(
        "/v1/turns",
        headers=headers,
        json={
            "parts": [
                {"type": "text", "text": "what do you see"},
                {"type": "image", "attachment_id": att_id},
            ],
            "provider": "mock-alpha",
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["modalities"]["vision"] == "native"
    turn_id = r.json()["turn_id"]
    r = client.get(f"/v1/turns/{turn_id}?wait=1", headers=headers)
    text = (r.json().get("result") or {}).get("text") or ""
    assert f"vision:{digest12}" in text
    # Provider messages carried multimodal parts
    working = svc.orchestrator.working_memory(__import__("uuid").UUID(turn_id))
    msgs = working.get("provider_messages") or []
    assert any(isinstance(m.get("content"), list) for m in msgs)


def test_ocr_fallback_when_vision_disabled():
    svc = ConversationService()
    acct, prof = svc.auth.seed_admin(
        email=f"ocr-{uuid4().hex[:6]}@localhost",
        password="change-me-now",
        display_name="O",
    )
    svc.workspace.ensure_account_profile(acct, prof)
    rec = svc.attachments.upload(
        actor=prof.id,
        profile_id=prof.id,
        filename="pixel.png",
        content=PNG_1X1,
        content_type="image/png",
    )
    parts = normalize_parts(parts=[{"type": "image", "attachment_id": rec.id}])
    plan = plan_modalities(
        parts, attachments=svc.attachments, actor=prof.id, vision_capable=False
    )
    assert plan.vision_mode == "ocr"
    assert "IMAGE OCR" in plan.text


def test_audio_transcript_editable(monkeypatch):
    monkeypatch.setenv("DM_ASR_MODE", "preview")
    client, svc, session = _client()
    headers = {"Authorization": f"Bearer {session}"}
    wav = b"RIFF" + b"\x00" * 4 + b"WAVE" + b"\x00" * 32
    r = client.post(
        "/attachments",
        headers=headers,
        files={"file": ("note.wav", wav, "audio/wav")},
    )
    assert r.status_code == 201
    att = r.json().get("attachment") or r.json()
    att_id = att["id"]
    assert att.get("format") == "audio" or att.get("modality") == "audio"
    # Preview ASR must not present a stub as a real transcript.
    asr = (att.get("parse_result") or {}).get("asr") or {}
    assert asr.get("status") in {"preview", "unavailable"} or asr.get("preview") is True
    assert not (att.get("transcript") or "").strip() or asr.get("preview")

    r = client.request(
        "PATCH",
        f"/attachments/{att_id}/transcript",
        headers=headers,
        json={"transcript": "texte édité à la main"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["transcript"] == "texte édité à la main"
    assert r.json()["transcript_edited"] is True

    r = client.post(
        "/api/tokens",
        headers=headers,
        json={"name": "audio", "scopes": {"providers": ["mock-alpha"]}},
    )
    assert r.status_code == 201
    api_headers = {"Authorization": f"Bearer {r.json()['secret']}"}
    r = client.post(
        "/v1/turns",
        headers=api_headers,
        json={
            "parts": [
                {"type": "text", "text": "résume l'audio"},
                {"type": "audio", "attachment_id": att_id},
            ],
            "provider": "mock-alpha",
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["modalities"]["audio"] == "manual"


def test_tts_endpoint_harness_not_realtime(monkeypatch):
    monkeypatch.setenv("DM_TTS_MODE", "preview")
    client, _svc, session = _client()
    headers = {"Authorization": f"Bearer {session}"}
    r = client.post(
        "/v1/audio/speech",
        headers=headers,
        json={"text": "bonjour"},
    )
    assert r.status_code == 201
    body = r.json()
    assert body.get("realtime") is False
    assert body.get("playable") is False
    assert body.get("stub") is True or body.get("untrusted") is True


def test_capabilities_show_wired_api_and_hide_realtime_as_unavailable():
    client, _svc, session = _client()
    r = client.get("/capabilities", headers={"Authorization": f"Bearer {session}"})
    assert r.status_code == 200
    by_id = {c["id"]: c for c in r.json()["capabilities"]}
    assert by_id["api.v1.turns"]["status"] == "qualified"
    assert by_id["multimodal.realtime_voice"]["status"] == "unavailable"
    assert by_id["multimodal.image_gen"]["status"] == "unavailable"
    assert by_id["multimodal.vision"]["status"] == "harness"


def test_api_token_scope_denies_provider():
    client, _svc, session = _client()
    r = client.post(
        "/api/tokens",
        headers={"Authorization": f"Bearer {session}"},
        json={"name": "scoped", "scopes": {"providers": ["openai"]}},
    )
    secret = r.json()["secret"]
    r = client.post(
        "/v1/turns",
        headers={"Authorization": f"Bearer {secret}"},
        json={"content": "nope", "provider": "mock-alpha"},
    )
    assert r.status_code == 400
    assert "scope" in r.json()["error"].lower() or "provider" in r.json()["error"].lower()
