"""Étape 8 — Canvas, exécution locale, fichiers restitués (post-129fac8).

Exécution volontaire version affichée (id+digest), conflit 409, download
nom/extension, sandboxd unavailable/demo, retry publication, cancel sans
double pub, Chromium/API surfaces.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http.app import create_app
from double_miroir.adapters.persistence.attachment_store import InMemoryAttachmentStore
from double_miroir.adapters.persistence.object_store import LocalObjectStore
from double_miroir.app.artifacts.code_canvas import download_filename
from double_miroir.app.attachments import AttachmentService
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.tools.execution import build_execution_tool_stack
from double_miroir.app.tools.execution_allowlist import CODE_ANNOUNCED_TOOLS
from double_miroir.domain.entities import ArtifactKind
from double_miroir.domain.errors import VersionConflictError
from double_miroir.domain.states import RunState
from double_miroir.sandboxd.isolation import generated_code_execution_status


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


def _client(tmp_path: Path | None = None):
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    attachments = None
    if tmp_path is not None:
        attachments = AttachmentService(
            store=InMemoryAttachmentStore(),
            object_store=LocalObjectStore(root=tmp_path / "objects"),
            root=tmp_path / "att",
        )
    svc = _svc(attachments=attachments) if attachments else _svc()
    email = f"e8-{uuid4().hex[:8]}@localhost"
    acct, prof, session = svc.auth.register(
        email=email, display_name="E8", password="change-me-now"
    )
    svc.workspace.ensure_account_profile(acct, prof)
    return TestClient(create_app(svc)), svc, session, prof


def test_download_filename_preserves_language_extension():
    assert download_filename("script.py", "python", version=2).endswith(".v2.py")
    assert download_filename("notes", "markdown", version=1) == "notes.v1.md"
    assert download_filename("data.txt", "python", version=3) == "data.v3.py"
    assert download_filename("index.html", "html").endswith(".html")


def test_canvas_download_preserves_extension(tmp_path: Path):
    client, svc, session, prof = _client(tmp_path)
    headers = {"Authorization": f"Bearer {session}"}
    art, ver = svc.artifacts.create(
        profile_id=prof.id,
        title="script.py",
        content="print(1)\n",
        kind=ArtifactKind.CODE,
        language="python",
    )
    r = client.get(
        f"/artifacts/{art.id}/content?version={ver.version}",
        headers=headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["download_filename"].endswith(".v1.py")
    assert body["content_hash"] == ver.content_hash


def test_canvas_save_conflict_returns_409(tmp_path: Path):
    client, svc, session, prof = _client(tmp_path)
    headers = {"Authorization": f"Bearer {session}"}
    art, ver = svc.artifacts.create(
        profile_id=prof.id,
        title="conflict.py",
        content="a = 1\n",
        kind=ArtifactKind.CODE,
        language="python",
    )
    # Advance to v2 behind the client's back.
    svc.artifacts.add_version(
        artifact_id=art.id,
        actor=prof.id,
        content="a = 2\n",
        summary="stale base",
    )
    r = client.post(
        f"/artifacts/{art.id}/versions",
        headers=headers,
        json={
            "content": "a = 3\n",
            "base_version": ver.version,
            "expected_content_hash": ver.content_hash,
            "summary": "stale save",
        },
    )
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["type"] == "VersionConflictError"
    assert body["latest_version"] == 2


def test_canvas_run_displayed_version_uses_artifact_digest(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DM_EXEC_DEMO", "1")
    client, svc, session, prof = _client(tmp_path)
    headers = {"Authorization": f"Bearer {session}"}
    art, v1 = svc.artifacts.create(
        profile_id=prof.id,
        title="run.py",
        content="print('V1')\n",
        kind=ArtifactKind.CODE,
        language="python",
    )
    v2 = svc.artifacts.add_version(
        artifact_id=art.id,
        actor=prof.id,
        content="print('V2_PROOF')\n",
        summary="v2",
    )
    # Execute frozen v2 digest (not whatever is typed in the editor).
    r = client.post(
        f"/artifacts/{art.id}/exec",
        headers=headers,
        json={"version": v2.version, "content_hash": v2.content_hash},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["version"] == v2.version
    assert body["content_hash"] == v2.content_hash
    assert "V2_PROOF" in (body.get("stdout") or "")
    assert "V1" not in (body.get("stdout") or "")
    assert body.get("exit_code") == 0
    assert "stdout" in body and "stderr" in body
    # Wrong digest → 409
    r = client.post(
        f"/artifacts/{art.id}/exec",
        headers=headers,
        json={"version": v2.version, "content_hash": v1.content_hash},
    )
    assert r.status_code == 409


def test_code_exec_unavailable_without_demo_and_no_microvm(monkeypatch):
    monkeypatch.delenv("DM_EXEC_DEMO", raising=False)
    monkeypatch.setenv("DM_EXEC_DEMO", "0")
    gen = generated_code_execution_status()
    if gen["status"] == "available":
        pytest.skip("microVM available in this environment")
    stack = build_execution_tool_stack(allow_demo_exec=False)
    inv = stack.invoker.invoke(
        "code.exec",
        {
            "source": "print(1)\n",
            "run_id": str(uuid4()),
            "profile_id": str(uuid4()),
        },
        idempotency_key=f"e8-unavail-{uuid4().hex[:8]}",
        allowed_tools=frozenset(CODE_ANNOUNCED_TOOLS),
    )
    assert inv.output.get("ok") is False
    assert inv.output.get("status") == "unavailable"
    assert inv.output.get("error")


def test_demo_exec_marked_when_dm_exec_demo(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DM_EXEC_DEMO", "1")
    gen = generated_code_execution_status()
    stack = build_execution_tool_stack(
        workspace_root=tmp_path / "ws",
        allow_demo_exec=True,
    )
    inv = stack.invoker.invoke(
        "code.exec",
        {
            "source": "import sys\nprint('ok')\nprint('err', file=sys.stderr)\n",
            "run_id": str(uuid4()),
            "profile_id": str(uuid4()),
        },
        idempotency_key=f"e8-demo-{uuid4().hex[:8]}",
        allowed_tools=frozenset(CODE_ANNOUNCED_TOOLS),
    )
    assert inv.output.get("ok") is True
    assert "ok" in (inv.output.get("stdout") or "")
    assert "err" in (inv.output.get("stderr") or "")
    assert inv.output.get("exit_code") == 0
    if gen["status"] != "available":
        assert inv.output.get("demo_limited") is True


def test_asset_registration_failure_surfaces_or_retries(tmp_path: Path):
    calls = {"n": 0}

    def flaky(**kwargs):
        calls["n"] += 1
        if calls["n"] < 2:
            raise RuntimeError("transient publish")
        return AttachmentService(
            store=InMemoryAttachmentStore(),
            object_store=LocalObjectStore(root=tmp_path / "obj"),
            root=tmp_path / "att",
        ).upload(**kwargs)

    stack = build_execution_tool_stack(
        workspace_root=tmp_path / "ws",
        asset_registrar=flaky,
        allow_demo_exec=True,
    )
    inv = stack.invoker.invoke(
        "code.exec",
        {
            "source": "open('out.csv','w').write('café,42\\n')\nprint('done')\n",
            "run_id": str(uuid4()),
            "profile_id": str(uuid4()),
        },
        idempotency_key=f"e8-retry-{uuid4().hex[:8]}",
        allowed_tools=frozenset(CODE_ANNOUNCED_TOOLS),
    )
    assert inv.output.get("ok") is True
    assets = inv.output.get("assets") or []
    assert assets
    assert not any(a.get("publish_failed") for a in assets)
    assert calls["n"] >= 2

    # Permanent failure → publish_failed row.
    def always_fail(**kwargs):
        raise RuntimeError("permanent")

    stack2 = build_execution_tool_stack(
        workspace_root=tmp_path / "ws2",
        asset_registrar=always_fail,
        allow_demo_exec=True,
    )
    inv2 = stack2.invoker.invoke(
        "code.exec",
        {
            "source": "open('x.txt','w').write('x')\n",
            "run_id": str(uuid4()),
            "profile_id": str(uuid4()),
        },
        idempotency_key=f"e8-fail-{uuid4().hex[:8]}",
        allowed_tools=frozenset(CODE_ANNOUNCED_TOOLS),
    )
    failed = [a for a in (inv2.output.get("assets") or []) if a.get("publish_failed")]
    assert failed


def test_cancel_run_single_assistant_message():
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email=f"e8c-{uuid4().hex[:6]}@ex.com", display_name="C")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _user = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="cancel me please",
        provider="mock-alpha",
    )
    # Mark cancelled then finalize twice — one assistant commit only.
    if run.state not in {
        RunState.COMPLETE,
        RunState.CANCELLED,
        RunState.FAILED,
        RunState.BUDGET_EXCEEDED,
        RunState.OUTPUT_LIMITED,
        RunState.REFUSED,
    }:
        svc.orchestrator.advance(run.id, RunState.CANCELLED, reason="cancel_requested")
    svc._finalize_assistant_message(run.id)
    first_id = svc.orchestrator.get(run.id).assistant_message_id
    svc._finalize_assistant_message(run.id)
    svc.cancel(run.id)
    svc.cancel(run.id)
    run2 = svc.orchestrator.get(run.id)
    assert run2.assistant_message_id == first_id
    msgs = svc.list_messages(conv.id, actor=profile.id)
    asst = [m for m in msgs if str(m.role.value) == "assistant"]
    assert len(asst) == 1
    assert asst[0].id == first_id


def test_unicode_csv_via_canvas_exec(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DM_EXEC_DEMO", "1")
    client, svc, session, prof = _client(tmp_path)
    headers = {"Authorization": f"Bearer {session}"}
    source = (
        "import csv\n"
        "with open('outputs/résumé.csv','w',encoding='utf-8',newline='') as f:\n"
        "    w=csv.writer(f)\n"
        "    w.writerow(['café','日本語',42])\n"
        "print('csv-ok')\n"
    )
    # Ensure outputs/ exists in workspace via writing through exec path.
    art, ver = svc.artifacts.create(
        profile_id=prof.id,
        title="csv_out.py",
        content=source,
        kind=ArtifactKind.CODE,
        language="python",
    )
    r = client.post(
        f"/artifacts/{art.id}/exec",
        headers=headers,
        json={"version": ver.version, "content_hash": ver.content_hash},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("exit_code") == 0
    assert "csv-ok" in (body.get("stdout") or "")
    # Assets may include the unicode CSV when registrar present.
    assets = body.get("assets") or []
    if assets:
        ok_assets = [a for a in assets if not a.get("publish_failed") and a.get("id")]
        if ok_assets:
            att_id = ok_assets[0]["id"]
            dl = client.get(f"/attachments/{att_id}/download", headers=headers)
            assert dl.status_code == 200
            assert dl.headers.get("x-content-hash")
            assert "café" in dl.content.decode("utf-8") or "csv" in (
                ok_assets[0].get("filename") or ""
            )


def test_spa_canvas_exec_controls_present():
    html = Path("src/double_miroir/adapters/http/static/index.html").read_text()
    js = Path("src/double_miroir/adapters/http/static/app.js").read_text()
    assert 'id="btn-exec-artifact"' in html
    assert 'id="artifact-exec-out"' in html
    assert "/artifacts/" in js and "/exec" in js
    assert "expected_content_hash" in js
    assert "base_version" in js
    assert "download_filename" in js
    assert "activeArtifactHash" in js


def test_add_version_conflict_raises():
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email=f"e8v-{uuid4().hex[:6]}@ex.com", display_name="V")
    art, ver = svc.artifacts.create(
        profile_id=profile.id,
        title="x.py",
        content="1\n",
        kind=ArtifactKind.CODE,
        language="python",
    )
    svc.artifacts.add_version(artifact_id=art.id, actor=profile.id, content="2\n")
    with pytest.raises(VersionConflictError):
        svc.artifacts.add_version(
            artifact_id=art.id,
            actor=profile.id,
            content="3\n",
            base_version=ver.version,
            expected_content_hash=ver.content_hash,
        )


def test_isolation_endpoint_reports_honest_status(tmp_path: Path):
    client, _svc, session, _prof = _client(tmp_path)
    headers = {"Authorization": f"Bearer {session}"}
    r = client.get("/isolation", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body.get("generated_code_execution") in {"available", "unavailable"}
    if body.get("generated_code_execution") == "unavailable":
        assert body.get("microvm_available") is False
