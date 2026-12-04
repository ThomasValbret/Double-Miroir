"""Contre-audit lot 6 — outils annoncés/autorisés/exécutés/attestés, isolation, sorties durables."""

from __future__ import annotations

import csv
import io
import time
import zipfile
from pathlib import Path
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http.app import create_app
from double_miroir.adapters.persistence.artifact_store import InMemoryArtifactStore
from double_miroir.adapters.persistence.attachment_store import InMemoryAttachmentStore
from double_miroir.adapters.persistence.object_store import LocalObjectStore
from double_miroir.app.artifacts.manager import ArtifactManager
from double_miroir.app.attachments import AttachmentService
from double_miroir.app.auth import AuthService
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.intake import IntentRoute
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.exec import isolation_guarantees
from double_miroir.app.tools.execution import build_execution_tool_stack
from double_miroir.app.tools.execution_allowlist import (
    CHAT_SUPPORTED_TOOLS,
    CODE_ANNOUNCED_TOOLS,
)
from double_miroir.domain.entities import ArtifactKind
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


def _wait_complete(svc: ConversationService, run_id, *, timeout: float = 8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = svc.orchestrator.get(run_id)
        if run.state in {
            RunState.COMPLETE,
            RunState.FAILED,
            RunState.CANCELLED,
            RunState.BUDGET_EXCEEDED,
            RunState.OUTPUT_LIMITED,
            RunState.REFUSED,
        }:
            return run
        time.sleep(0.05)
    return svc.orchestrator.get(run_id)


def test_announced_tools_include_execution_surface():
    intent = IntentRoute(code=True, conversationnelle=False, urgence_outils="haute")
    auto = intent.tool_names()
    announced = intent.announced_tool_names()
    assert auto == ["code.exec"]
    for name in CODE_ANNOUNCED_TOOLS:
        assert name in announced
    assert "git.push" not in announced
    assert "host.command" in CHAT_SUPPORTED_TOOLS


def test_tool_outside_allowlist_refused_with_receipt():
    stack = build_execution_tool_stack(allow_demo_exec=True)
    allowed = frozenset({"code.exec", "sandbox.isolation_status"})
    inv = stack.invoker.invoke(
        "git.push",
        {"task_id": "x", "run_id": str(uuid4())},
        idempotency_key="lot6-refuse-git",
        allowed_tools=allowed,
    )
    assert inv.output["ok"] is False
    assert inv.output["refused"] is True
    assert "not_in_announced_allowlist" in inv.output["error"]
    receipt = stack.ledger.get("lot6-refuse-git")
    assert receipt is not None
    assert receipt.status == "failed"

    # Unknown / undeclared name also attested.
    inv2 = stack.invoker.invoke(
        "shell.rm_rf",
        {"path": "/"},
        idempotency_key="lot6-unknown",
        allowed_tools=allowed,
    )
    assert inv2.output["refused"] is True
    assert stack.ledger.get("lot6-unknown").status == "failed"


def test_isolation_honest_when_microvm_unavailable():
    g = isolation_guarantees()
    assert g["network"] in {"closed_by_default", "policy_disabled_not_netns"}
    assert g.get("generated_code_execution") in {"available", "unavailable"}
    if not g.get("microvm_available"):
        assert g["network"] == "policy_disabled_not_netns"
        assert g["filesystem"] == "path_scoped_userspace"
        assert g["generated_code_execution"] == "unavailable"
    assert g["secrets_in_scope"] is False
    if not g["microvm_available"]:
        assert g["backend"] == "reinforced_subprocess"
        assert any("microVM unavailable" in n or "subprocess" in n.lower() for n in g["notes"])
    else:
        assert g["backend"] == "microvm"


def test_unicode_outputs_survive_restart(tmp_path: Path):
    store = InMemoryAttachmentStore()
    objects = LocalObjectStore(root=tmp_path / "objects")
    attachments = AttachmentService(
        store=store, object_store=objects, root=tmp_path / "att"
    )
    stack = build_execution_tool_stack(
        workspace_root=tmp_path / "ws",
        asset_registrar=lambda **kw: attachments.upload(**kw),
        allow_demo_exec=True,
    )
    profile = uuid4()
    run_id = uuid4()
    source = (
        "text='café résumé 日本語 — €42\\n'\n"
        "open('out_unicode.txt','w',encoding='utf-8').write(text)\n"
        "print(text.strip())\n"
    )
    inv = stack.invoker.invoke(
        "code.exec",
        {
            "source": source,
            "run_id": str(run_id),
            "profile_id": str(profile),
        },
        idempotency_key="lot6-unicode",
        allowed_tools=frozenset(CODE_ANNOUNCED_TOOLS),
    )
    assert inv.output["ok"] is True
    assert "café" in inv.output["stdout"]
    assert "日本語" in inv.output["stdout"]
    assets = inv.output.get("assets") or []
    assert assets
    asset_id = assets[0]["id"]

    # Restart simulation: new AttachmentService, same durable stores.
    attachments2 = AttachmentService(
        store=store, object_store=objects, root=tmp_path / "att"
    )
    record, blob = attachments2.download(__import__("uuid").UUID(asset_id), actor=profile)
    body = blob.decode("utf-8")
    assert "café" in body and "日本語" in body and "€42" in body
    assert record.content_hash
    assert stack.ledger.get("lot6-unicode").status == "succeeded"


def test_canvas_pins_survive_restart(tmp_path: Path):
    store = InMemoryArtifactStore()
    objects = LocalObjectStore(root=tmp_path / "obj")
    artifacts = ArtifactManager(store=objects, artifact_store=store)
    attachments = AttachmentService(store=InMemoryAttachmentStore(), root=tmp_path / "att")
    svc = _svc(artifacts=artifacts, attachments=attachments)
    profile, _ = svc.bootstrap_profile(email="lot6@ex.com", display_name="L6")
    project = svc.create_project(owner_profile_id=profile.id, name="P")
    conv = svc.create_conversation(
        profile_id=profile.id, project_id=project.id, title="canvas"
    )
    art, _ = svc.artifacts.create(
        profile_id=profile.id,
        title="notes.py",
        content="# café\nprint('日本語')\n",
        kind=ArtifactKind.CODE,
        conversation_id=conv.id,
        language="python",
    )
    ver = svc.artifacts.add_version(
        artifact_id=art.id,
        actor=profile.id,
        content="# café\nprint('日本語 — pin')\n",
        summary="unicode edit",
    )
    pin = svc.note_canvas_edit(
        artifact_id=art.id,
        actor=profile.id,
        version=ver.version,
        conversation_id=conv.id,
    )
    assert pin["version"] == ver.version

    svc2 = _svc(
        artifacts=ArtifactManager(store=objects, artifact_store=store),
        attachments=attachments,
    )
    pending = svc2.pending_canvas_pins(conv.id)
    assert pending and pending[0]["version"] == ver.version
    body = svc2.artifacts.read_content(art.id, actor=profile.id).decode("utf-8")
    assert "日本語 — pin" in body
    consumed = svc2.consume_canvas_pins(conv.id)
    assert consumed
    assert svc2.pending_canvas_pins(conv.id) == []


def test_csv_archive_via_chat_and_api(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DM_ALLOW_PLAIN_PASSWORD", "1")
    store = InMemoryAttachmentStore()
    objects = LocalObjectStore(root=tmp_path / "objects")
    attachments = AttachmentService(
        store=store, object_store=objects, root=tmp_path / "att"
    )
    artifacts = ArtifactManager(
        store=objects, artifact_store=InMemoryArtifactStore()
    )
    auth = AuthService()
    account, profile, _token = auth.register(
        email="lot6csv@localhost",
        display_name="Lot6CSV",
        password="secret-lot6",
    )
    svc = _svc(auth=auth, attachments=attachments, artifacts=artifacts)
    svc.workspace.ensure_account_profile(account, profile)
    project = svc.create_project(owner_profile_id=profile.id, name="CSV")
    conv = svc.create_conversation(
        profile_id=profile.id, project_id=project.id, title="calc"
    )

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["n", "libellé", "v"])
    w.writerow([1, "café", 10])
    w.writerow([2, "東京", 20])
    w.writerow([3, "München", 30])
    csv_bytes = buf.getvalue().encode("utf-8")
    uploaded = attachments.upload(
        actor=profile.id,
        profile_id=profile.id,
        filename="in.csv",
        content=csv_bytes,
        content_type="text/csv",
        project_id=project.id,
    )

    message = (
        "Exécute ce calcul CSV:\n"
        "```python\n"
        "import csv, zipfile\n"
        "rows=list(csv.DictReader(open('in.csv',encoding='utf-8')))\n"
        "total=sum(int(r['v']) for r in rows)\n"
        "open('out.csv','w',encoding='utf-8',newline='').write('total,note\\n%d,café-東京\\n'%total)\n"
        "with zipfile.ZipFile('out.zip','w') as z: z.write('out.csv')\n"
        "print(total)\n"
        "```\n"
    )
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content=message,
        attachment_ids=[uploaded.id],
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    done = _wait_complete(svc, run.id)
    working = svc.orchestrator.working_memory(run.id)
    assert done.state is RunState.COMPLETE, (done.state, working.get("generation_budget"), working.get("refuse_reason"))
    announced = working.get("announced_tools") or []
    assert "code.exec" in announced
    assert "host.command" in announced
    attestations = working.get("tool_attestations") or []
    assert any(a.get("tool") == "code.exec" and a.get("executed") for a in attestations)
    obs = working.get("tool_observations") or []
    code_obs = next(o for o in obs if o.get("tool") == "code.exec")
    assert code_obs.get("ok") is True
    assert "60" in str((code_obs.get("output") or {}).get("stdout") or "")
    assets = (code_obs.get("output") or {}).get("assets") or []
    assert assets
    # Prefer zip then csv.
    by_name = {a.get("filename") or a.get("name"): a for a in assets}
    assert "out.csv" in by_name or any(
        str(a.get("filename", "")).endswith(".csv") for a in assets
    )
    csv_asset = by_name.get("out.csv") or next(
        a for a in assets if str(a.get("filename", "")).endswith(".csv")
    )
    zip_asset = by_name.get("out.zip") or next(
        (a for a in assets if str(a.get("filename", "")).endswith(".zip")), None
    )

    # Archive also via declared host.command (allowlist), attested.
    host_inv = svc.tools.invoker.invoke(
        "host.command",
        {
            "command": "zip",
            "argv": ["host_out.zip", "out.csv"],
            "run_id": str(run.id),
            "profile_id": str(profile.id),
            "project_id": str(project.id),
        },
        idempotency_key=f"{run.id}:host-zip",
        allowed_tools=frozenset(announced),
    )
    assert host_inv.output["ok"] is True
    assert svc.tools.ledger.get(f"{run.id}:host-zip").status == "succeeded"

    # Hors liste refused even though registered.
    bad = svc.tools.invoker.invoke(
        "git.push",
        {"task_id": "nope", "run_id": str(run.id)},
        idempotency_key=f"{run.id}:git-deny",
        allowed_tools=frozenset(announced),
    )
    assert bad.output["refused"] is True

    client = TestClient(create_app(svc))
    login = client.post(
        "/auth/login",
        json={"email": "lot6csv@localhost", "password": "secret-lot6"},
    )
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['token']}"}

    # Restart-ish: new app wiring same stores.
    svc2 = _svc(auth=auth, attachments=attachments, artifacts=artifacts)
    svc2.workspace.ensure_account_profile(account, profile)
    client2 = TestClient(create_app(svc2))
    login2 = client2.post(
        "/auth/login",
        json={"email": "lot6csv@localhost", "password": "secret-lot6"},
    )
    headers2 = {"Authorization": f"Bearer {login2.json()['token']}"}

    dl = client2.get(f"/attachments/{csv_asset['id']}/download", headers=headers2)
    assert dl.status_code == 200
    text = dl.content.decode("utf-8")
    assert "60" in text and "café-東京" in text

    if zip_asset:
        zdl = client2.get(f"/attachments/{zip_asset['id']}/download", headers=headers2)
        assert zdl.status_code == 200
        with zipfile.ZipFile(io.BytesIO(zdl.content)) as zf:
            names = zf.namelist()
            assert any(n.endswith("out.csv") for n in names)

    iso = client.get("/isolation", headers=headers)
    assert iso.status_code == 200
    body = iso.json()
    assert body["network"] in {"closed_by_default", "policy_disabled_not_netns"}
    if not body.get("microvm_available"):
        assert body["generated_code_execution"] == "unavailable"
    assert body["secrets_in_scope"] is False
    if not body.get("microvm_available"):
        assert body["backend"] == "reinforced_subprocess"
