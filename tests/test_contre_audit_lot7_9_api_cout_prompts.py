"""Contre-audit lots 7–9 — API/modalités, instrumentation/coût, prompts versionnés."""

from __future__ import annotations

import base64
import hashlib
import os
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http import create_app
from double_miroir.adapters.providers.anthropic import _normalize_anthropic_content
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.intake import _heuristic_intent
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.modalities.parts import normalize_parts, plan_modalities
from double_miroir.app.multimodal.asr import PreviewTranscriptionProvider, asr_status
from double_miroir.app.prompt.catalog import CATALOG, SYSTEM_MAIN_V1, catalog_snapshot
from double_miroir.domain.states import RunState


PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c4944415408d763f8cfc00000000300010005fed4ef0000000049454e44ae426082"
)


def _svc(**kwargs) -> ConversationService:
    gateway = ProviderGateway(register_http=False)
    gateway.register(MockAlphaProvider())
    inference = ChatInferenceConfig(
        enable_intake_aux=False,
        enable_rewrite=False,
        enable_suggestions=False,
        enable_async_postprocess=False,
        enable_async_memory=False,
        enable_compaction=True,
        compaction_after_commit=True,
        local_title=True,
        compaction_trigger_turns=100,  # avoid compaction aux on short threads
    )
    return ConversationService(gateway=gateway, inference=inference, **kwargs)


def test_prompt_catalog_versions_and_fingerprints():
    assert "system.main" in CATALOG
    assert SYSTEM_MAIN_V1.version.startswith("9.1")
    snap = catalog_snapshot()
    assert len(snap) >= 12
    fps = {row["prompt_fingerprint"] for row in snap}
    assert len(fps) == len(snap)


def test_explain_code_without_execute_is_negated():
    intent = _heuristic_intent("Explique ce code sans le lancer")
    assert intent.code is False
    assert intent.effect == "negated"
    assert intent.goal == "answer"


def test_asr_preview_not_presented_as_live(monkeypatch):
    monkeypatch.setenv("DM_ASR_MODE", "preview")
    info = asr_status()
    assert info["status"] == "preview"
    assert info["demo_stub"] is True
    asr = PreviewTranscriptionProvider().transcribe(audio_ref="x")
    assert asr["preview"] is True
    assert asr["status"] == "preview"
    assert "[prévisualisation" in asr["text"] or "prévisualisation" in asr["text"]


def test_anthropic_converts_openai_vision_parts():
    content = [
        {"type": "text", "text": "couleur?"},
        {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64,QUJD"},
        },
    ]
    blocks = _normalize_anthropic_content(content)
    assert blocks[0]["type"] == "text"
    assert blocks[1]["type"] == "image"
    assert blocks[1]["source"]["type"] == "base64"
    assert blocks[1]["source"]["data"] == "QUJD"


def test_spa_and_api_share_vision_staging(monkeypatch):
    monkeypatch.setenv("DM_ASR_MODE", "preview")
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    svc = _svc()
    email = f"ca79-{uuid4().hex[:8]}@localhost"
    acct, prof, session = svc.auth.register(
        email=email, display_name="CA79", password="change-me-now"
    )
    svc.workspace.ensure_account_profile(acct, prof)
    client = TestClient(create_app(svc))
    headers = {"Authorization": f"Bearer {session}"}

    r = client.post(
        "/attachments",
        headers=headers,
        files={"file": ("pixel.png", PNG_1X1, "image/png")},
    )
    assert r.status_code == 201
    att_id = (r.json().get("attachment") or r.json())["id"]
    digest12 = hashlib.sha256(PNG_1X1).hexdigest()[:12]
    r = client.post(
        "/api/tokens",
        headers=headers,
        json={"name": "vision", "scopes": {"providers": ["mock-alpha"]}},
    )
    assert r.status_code == 201
    api_headers = {"Authorization": f"Bearer {r.json()['secret']}"}

    # API path (dedicated dm_live_ token)
    r = client.post(
        "/v1/turns",
        headers=api_headers,
        json={
            "parts": [
                {"type": "text", "text": "what do you see"},
                {"type": "image", "attachment_id": att_id},
            ],
            "provider": "mock-alpha",
        },
    )
    assert r.status_code == 201
    assert r.json()["modalities"]["vision"] == "native"
    turn_id = r.json()["turn_id"]
    r = client.get(f"/v1/turns/{turn_id}?wait=1", headers=api_headers)
    assert f"vision:{digest12}" in ((r.json().get("result") or {}).get("text") or "")

    # SPA chat path — same attachment_ids planning
    conv = svc.create_conversation(profile_id=prof.id)
    r = client.post(
        f"/conversations/{conv.id}/messages",
        headers=headers,
        json={
            "content": "what do you see",
            "provider": "mock-alpha",
            "attachment_ids": [att_id],
        },
    )
    assert r.status_code == 201, r.text
    run_id = r.json()["run"]["id"]
    # Drain
    for _ in range(50):
        run = svc.get_run(__import__("uuid").UUID(run_id))
        if run.state in {RunState.COMPLETE, RunState.OUTPUT_LIMITED, RunState.REFUSED}:
            break
        list(svc.stream_run(run.id))
    working = svc.orchestrator.working_memory(__import__("uuid").UUID(run_id))
    assert working.get("vision_mode") == "native"
    assert working.get("vision_parts")
    text = svc._stream_buffers.get(__import__("uuid").UUID(run_id), "")
    assert f"vision:{digest12}" in text or "vision:" in (
        (svc.workspace.list_messages(conv.id, actor=prof.id)[-1].content)
        if svc.workspace.list_messages(conv.id, actor=prof.id)
        else ""
    )


def test_eight_turns_instrumented_simple_path_local_title_no_aux():
    """Étape 8 recette: 8 tours instrumentés; voie simple = 1 main, 0 aux critique."""
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email="ca8@ex.com", display_name="CA8")
    conv = svc.create_conversation(profile_id=profile.id)
    summaries = []
    for i in range(8):
        run, _ = svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content=f"tour banal {i}",
            provider="mock-alpha",
            start_executor=False,
        )
        list(svc.stream_run(run.id))
        working = svc.orchestrator.working_memory(run.id)
        port = [
            r
            for r in svc.call_port.records()
            if r.run_id == str(run.id)
        ]
        main = [r for r in port if r.phase.startswith("main")]
        aux = [r for r in port if not r.phase.startswith("main")]
        assert len(main) == 1, f"tour {i}: expected 1 main, got {main}"
        assert len(aux) == 0, f"tour {i}: expected 0 aux, got {[(a.phase) for a in aux]}"
        assert working.get("postprocess", {}).get("title_source") == "local"
        assert working.get("usage_last")
        summaries.append(
            {
                "turn": i,
                "main": len(main),
                "aux": len(aux),
                "usage_kind": working["usage_last"].get("kind"),
                "title_source": working.get("postprocess", {}).get("title_source"),
            }
        )
    assert len(summaries) == 8
    assert all(s["aux"] == 0 and s["main"] == 1 for s in summaries)


def test_system_prompt_carries_catalog_fingerprint():
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email="prompt@ex.com", display_name="P")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="bonjour",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    working = svc.orchestrator.working_memory(run.id)
    skeleton = working.get("system_skeleton") or ""
    from double_miroir.app.prompt.catalog import SYSTEM_COMPACT_V1
    assert working["prompt_profile"]["selected"]=="compact"
    assert SYSTEM_COMPACT_V1.fingerprint in skeleton
    assert working["system_prompt_meta"]["prompt_id"]==SYSTEM_COMPACT_V1.id
    assert "system.main" in skeleton
    # No false universal capability claim.
    assert "Tu peux chercher sur le web, exécuter du code, mémoriser" not in skeleton


def test_audio_preview_mode_in_plan(monkeypatch):
    monkeypatch.setenv("DM_ASR_MODE", "preview")
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email="aud@ex.com", display_name="A")
    wav = b"RIFF" + b"\x00" * 4 + b"WAVE" + b"\x00" * 32
    rec = svc.attachments.upload(
        actor=profile.id,
        profile_id=profile.id,
        filename="note.wav",
        content=wav,
        content_type="audio/wav",
    )
    asr = (rec.parse_result or {}).get("asr") or {}
    assert asr.get("status") == "preview"
    assert not (rec.transcript or "").strip()
    parts = normalize_parts(
        parts=[
            {"type": "text", "text": "écoute"},
            {"type": "audio", "attachment_id": rec.id},
        ]
    )
    plan = plan_modalities(
        parts, attachments=svc.attachments, actor=profile.id, vision_capable=False
    )
    assert plan.audio_mode == "preview"
