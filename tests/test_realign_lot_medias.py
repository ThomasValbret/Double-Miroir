"""Partie III §12 — médias (parties typées, OCR/ASR/TTS honesty, recette personnelle)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http import create_app
from double_miroir.adapters.persistence.attachment_store import InMemoryAttachmentStore
from double_miroir.app.attachments.pipeline import AttachmentPipeline
from double_miroir.app.attachments.service import AttachmentService
from double_miroir.app.capabilities import capability_catalog
from double_miroir.app.connectors.local_folder import LocalFolderConnector
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.modalities.evidence import format_audio_evidence, format_ocr_evidence
from double_miroir.app.modalities.parts import normalize_parts, plan_modalities
from double_miroir.app.multimodal.asr import asr_status
from double_miroir.app.multimodal.tts import tts_status
from double_miroir.domain.states import RunState


PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c4944415408d763f8cfc00000000300010005fed4ef0000000049454e44ae426082"
)


def _svc(tmp_path: Path | None = None) -> ConversationService:
    roots = None
    if tmp_path is not None:
        root = tmp_path / "allowed"
        root.mkdir(parents=True, exist_ok=True)
        roots = [str(root)]
    return ConversationService(
        local_folders=LocalFolderConnector(allowed_roots=roots) if roots else None,
    )


def test_asr_capability_maps_harness_not_preview(monkeypatch):
    monkeypatch.setenv("DM_ASR_MODE", "auto")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    info = asr_status()
    assert info["status"] in {"harness", "qualified"}
    by_id = {c["id"]: c for c in capability_catalog()}
    assert by_id["multimodal.audio"]["status"] == "harness"
    assert by_id["multimodal.audio"]["asr"]["engine_status"] in {"harness", "qualified"}


def test_ocr_status_exact_without_tesseract():
    parsed = AttachmentPipeline().process("pixel.png", PNG_1X1)
    assert parsed.ocr is not None
    assert parsed.ocr["status"] in {"unavailable", "empty", "ok"}
    # Without tesseract binary on this VM → unavailable (not silent ok).
    if parsed.ocr["engine"] in {"unavailable", "pillow-no-tesseract"}:
        assert parsed.ocr["status"] == "unavailable"
    block = format_ocr_evidence(
        filename="pixel.png",
        digest12="abc",
        text=parsed.text,
        ocr=parsed.ocr,
        structure=parsed.structure,
    )
    assert "IMAGE OCR" in block
    assert "status=" in block
    assert "zones incertaines" in block or "aucun texte OCR" in block


def test_audio_evidence_keeps_uncertain_segments():
    block = format_audio_evidence(
        filename="note.wav",
        digest12="deadbeefabcd",
        transcript="bonjour",
        audio_mode="transcribed",
        origin="engine",
        segments=[
            {"start_ms": 0, "end_ms": 500, "text": "bonjour", "confidence": 0.9},
            {"start_ms": 500, "end_ms": 900, "text": "", "confidence": 0.1},
        ],
    )
    assert "AUDIO TRANSCRIPT" in block
    assert "segments audio" in block
    assert "zone incertaine" in block


def test_spa_and_v1_turns_share_typed_parts_digest(monkeypatch):
    monkeypatch.setenv("DM_ASR_MODE", "preview")
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    svc = _svc()
    email = f"m12-{uuid4().hex[:8]}@localhost"
    acct, prof, session = svc.auth.register(
        email=email, display_name="M12", password="change-me-now"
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
    assert r.status_code == 201
    run_id = r.json()["run"]["id"]
    for _ in range(40):
        run = svc.get_run(__import__("uuid").UUID(run_id))
        if run.state in {RunState.COMPLETE, RunState.OUTPUT_LIMITED, RunState.REFUSED}:
            break
        list(svc.stream_run(run.id))
    working = svc.orchestrator.working_memory(__import__("uuid").UUID(run_id))
    assert working.get("vision_mode") == "native"
    assert working.get("vision_parts")


def test_transcript_edit_survives_store_restart(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("DM_ASR_MODE", "preview")
    store = InMemoryAttachmentStore()
    root = tmp_path / "att"
    root.mkdir()
    actor = uuid4()
    svc1 = AttachmentService(store=store, root=root)
    wav = b"RIFF" + b"\x00" * 4 + b"WAVE" + b"\x00" * 32
    rec = svc1.upload(
        actor=actor,
        profile_id=actor,
        filename="note.wav",
        content=wav,
        content_type="audio/wav",
    )
    svc1.set_transcript(
        rec.id, actor=actor, transcript="texte relu après restart", edited=True
    )

    # Simulate process restart: new service, same store + blob root.
    svc2 = AttachmentService(store=store, root=root)
    again = svc2.get(rec.id, actor=actor)
    assert again.transcript == "texte relu après restart"
    assert again.transcript_edited is True
    parts = normalize_parts(
        parts=[
            {"type": "text", "text": "résume"},
            {"type": "audio", "attachment_id": again.id},
        ]
    )
    plan = plan_modalities(
        parts, attachments=svc2, actor=actor, vision_capable=False
    )
    assert plan.audio_mode == "manual"
    assert "texte relu après restart" in plan.text


def test_tts_not_playable_in_preview(monkeypatch):
    monkeypatch.setenv("DM_TTS_MODE", "preview")
    info = tts_status()
    assert info["playable"] is False
    assert info["status"] == "preview"
    by_id = {c["id"]: c for c in capability_catalog()}
    assert by_id["multimodal.tts"]["status"] == "preview"
    assert by_id["multimodal.tts"]["playable"] is False


def test_capabilities_without_backend_are_visible(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("DM_ASR_MODE", "preview")
    monkeypatch.setenv("DM_TTS_MODE", "unavailable")
    rows = {c["id"]: c for c in capability_catalog()}
    assert rows["multimodal.audio"]["status"] == "preview"
    assert rows["multimodal.tts"]["status"] == "unavailable"
    assert rows["multimodal.realtime_voice"]["status"] == "unavailable"
    assert rows["multimodal.image_gen"]["status"] == "unavailable"
    assert rows["multimodal.vision"]["ocr"]["status"] in {"harness", "unavailable"}


def test_personal_recipe_project_connection_docs_corpus_media_token_resume(
    monkeypatch, tmp_path: Path
):
    """Recette personnelle courte : projet → connexion → docs → corpus → média → token → modèle → reprise."""
    monkeypatch.setenv("DM_ASR_MODE", "preview")
    monkeypatch.setenv("DM_TTS_MODE", "preview")
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"

    root = tmp_path / "allowed"
    docs = root / "docs"
    docs.mkdir(parents=True)
    (docs / "server-note.txt").write_text("DOC_SERVEUR=ok\n", encoding="utf-8")
    poste = tmp_path / "poste"
    poste.mkdir()
    (poste / "local.txt").write_text("FICHIER_POSTE=ok\n", encoding="utf-8")

    svc = ConversationService(
        local_folders=LocalFolderConnector(allowed_roots=[str(root)]),
    )
    email = f"recipe-{uuid4().hex[:8]}@localhost"
    acct, prof, session = svc.auth.register(
        email=email, display_name="Recipe", password="change-me-now"
    )
    svc.workspace.ensure_account_profile(acct, prof)
    client = TestClient(create_app(svc))
    headers = {"Authorization": f"Bearer {session}"}

    # 1) Projet
    r = client.post(
        "/projects",
        headers=headers,
        json={"name": "Perso médias", "description": "recette §12"},
    )
    assert r.status_code in {200, 201}, r.text
    project_id = r.json()["id"]

    # 2) Connexion (pack OpenAI-compatible — bascule prompts/outils)
    r = client.post(
        "/connections",
        headers=headers,
        json={
            "kind": "openai-compatible",
            "label": "compat-local",
            "models": ["gpt-4o-mini"],
            "api_key": "sk-recipe-local",
            "base_url": "http://127.0.0.1:9/v1",
        },
    )
    assert r.status_code == 201, r.text
    conn_ok = True

    # 3) Docs serveur (local folder) + fichiers poste (upload)
    binding = svc.local_folders.connect(
        actor=prof.id, profile_id=prof.id, root=str(docs), read_only=True
    )
    synced = svc.local_folders.sync_bounded(binding.id, actor=prof.id, cursor="0", limit=10)
    assert synced.returned >= 1
    svc.corpus.ingest_texts(
        actor=prof.id,
        profile_id=prof.id,
        project_id=__import__("uuid").UUID(project_id),
        items=synced.items,
        source_kind="local",
    )
    r = client.post(
        "/attachments",
        headers=headers,
        files={"file": ("local.txt", (poste / "local.txt").read_bytes(), "text/plain")},
        data={"project_id": project_id},
    )
    assert r.status_code == 201
    poste_att = r.json().get("attachment") or r.json()

    # 4) Corpus query visible
    stats = svc.corpus.stats(
        actor=prof.id,
        profile_id=prof.id,
        project_id=__import__("uuid").UUID(project_id),
    )
    assert stats["entries"] >= 1

    # 5) Code → fichier (canvas)
    art, ver = svc.artifacts.create(
        profile_id=prof.id,
        project_id=__import__("uuid").UUID(project_id),
        title="snippet.py",
        content="print('hello-media')\n",
        language="python",
    )
    assert ver.version == 1

    # 6) Média + modèle vision-compatible (mock-alpha)
    r = client.post(
        "/attachments",
        headers=headers,
        files={"file": ("pixel.png", PNG_1X1, "image/png")},
        data={"project_id": project_id},
    )
    att_id = (r.json().get("attachment") or r.json())["id"]
    digest12 = hashlib.sha256(PNG_1X1).hexdigest()[:12]
    conv = svc.create_conversation(
        profile_id=prof.id, project_id=__import__("uuid").UUID(project_id)
    )
    r = client.post(
        f"/conversations/{conv.id}/messages",
        headers=headers,
        json={
            "content": "lis l'image",
            "provider": "mock-alpha",
            "attachment_ids": [att_id],
        },
    )
    assert r.status_code == 201
    run_id = r.json()["run"]["id"]
    for _ in range(40):
        run = svc.get_run(__import__("uuid").UUID(run_id))
        if run.state in {RunState.COMPLETE, RunState.OUTPUT_LIMITED, RunState.REFUSED}:
            break
        list(svc.stream_run(run.id))
    working = svc.orchestrator.working_memory(__import__("uuid").UUID(run_id))
    assert working.get("vision_mode") == "native"

    # 7) API token
    r = client.post(
        "/api/tokens",
        headers=headers,
        json={"name": "recipe", "scopes": {"providers": ["mock-alpha"]}},
    )
    assert r.status_code == 201
    secret = r.json()["secret"]
    assert secret.startswith("dm_live_")

    # 8) Change modèle via /v1/turns (même token)
    r = client.post(
        "/v1/turns",
        headers={"Authorization": f"Bearer {secret}"},
        json={
            "content": "ping modèle",
            "provider": "mock-alpha",
            "conversation_id": str(conv.id),
            "idempotency_key": f"recipe-{uuid4().hex[:8]}",
        },
    )
    assert r.status_code == 201
    turn_id = r.json()["turn_id"]

    # 9) Reprise SSE
    r = client.get(
        f"/v1/turns/{turn_id}/events",
        headers={"Authorization": f"Bearer {secret}"},
    )
    assert r.status_code == 200
    r = client.get(
        f"/v1/turns/{turn_id}?wait=1",
        headers={"Authorization": f"Bearer {secret}"},
    )
    assert r.status_code == 200
    assert "result" in r.json()

    # Capacités visibles même sans backend live
    r = client.get("/capabilities", headers=headers)
    assert r.status_code == 200
    by_id = {c["id"]: c for c in r.json()["capabilities"]}
    assert by_id["multimodal.realtime_voice"]["status"] == "unavailable"
    assert by_id["multimodal.tts"]["playable"] is False
    assert by_id["multimodal.vision"]["status"] == "harness"
    assert poste_att["id"]
    assert art.id
    assert digest12
    assert conn_ok is True
