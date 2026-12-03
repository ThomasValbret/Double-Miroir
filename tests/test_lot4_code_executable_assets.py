"""Lot 4 — code.exec chat registry, workspace, assets durables, canvas pins."""

from __future__ import annotations

import csv
import io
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
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.exec import RunWorkspace, WorkspaceExecError, isolation_guarantees
from double_miroir.app.tools.execution import build_execution_tool_stack, extract_python_source
from double_miroir.domain.entities import ArtifactKind


def test_code_exec_in_conversation_registry():
    svc = ConversationService()
    names = {d.name for d in svc.tools.registry.list()}
    assert "code.exec" in names
    assert "workspace.write" in names
    assert "workspace.read" in names
    assert "host.command" in names
    assert "sandbox.isolation_status" in names
    # Receipts shared with chat tools.
    inv = svc.tools.invoker.invoke(
        "code.exec",
        {
            "source": "print(3*9)\n",
            "run_id": str(uuid4()),
            "profile_id": str(uuid4()),
        },
        idempotency_key="lot4-exec-27",
    )
    assert inv.output["ok"] is True
    assert "27" in inv.output["stdout"]
    assert inv.output["network_enabled"] is False
    receipt = svc.tools.ledger.get("lot4-exec-27")
    assert receipt is not None
    assert receipt.status == "succeeded"


def test_isolation_guarantees_announce_real_limits():
    g = isolation_guarantees()
    assert g["network"] in {"closed_by_default", "policy_disabled_not_netns"}
    assert g.get("generated_code_execution") in {"available", "unavailable"}
    if not g.get("microvm_available"):
        assert g["network"] == "policy_disabled_not_netns"
        assert g["filesystem"] == "path_scoped_userspace"
        assert g["generated_code_execution"] == "unavailable"
    assert g["secrets_in_scope"] is False
    assert g["limits"]["wall_seconds"] > 0
    assert g["limits"]["memory_bytes"] > 0
    assert any("subprocess" in n.lower() or "microVM" in n for n in g["notes"])


def test_workspace_path_traversal_refused(tmp_path: Path):
    ws = RunWorkspace(root=tmp_path / "ws", profile_id=uuid4())
    with pytest.raises(WorkspaceExecError):
        ws.read("../etc/passwd")
    with pytest.raises(WorkspaceExecError):
        ws.write("/tmp/x", b"no")
    with pytest.raises(WorkspaceExecError):
        ws.resolve("foo/../../etc/passwd")


def test_csv_calc_archive_download_receipt_restart(tmp_path: Path):
    """Recette : CSV → calcul → CSV/archive ; download octets ; reçu ; redémarrage."""
    store = InMemoryAttachmentStore()
    objects = LocalObjectStore(root=tmp_path / "objects")
    attachments = AttachmentService(
        store=store, object_store=objects, root=tmp_path / "att"
    )
    artifact_store = InMemoryArtifactStore()
    artifacts = ArtifactManager(store=objects, artifact_store=artifact_store)

    def _register(**kwargs):
        return attachments.upload(**kwargs)

    stack = build_execution_tool_stack(
        workspace_root=tmp_path / "workspaces",
        asset_registrar=_register,
        allow_demo_exec=True,
    )
    profile = uuid4()
    run_id = uuid4()
    project = uuid4()

    # Input CSV
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["n", "v"])
    w.writerow([1, 10])
    w.writerow([2, 20])
    w.writerow([3, 30])
    csv_bytes = buf.getvalue().encode("utf-8")

    inv_write = stack.invoker.invoke(
        "workspace.write",
        {
            "path": "in.csv",
            "content": csv_bytes.decode("utf-8"),
            "run_id": str(run_id),
            "profile_id": str(profile),
            "project_id": str(project),
        },
        idempotency_key="lot4-ws-write",
    )
    assert inv_write.output["ok"] is True

    source = (
        "import csv\n"
        "rows=list(csv.DictReader(open('in.csv')))\n"
        "total=sum(int(r['v']) for r in rows)\n"
        "with open('out.csv','w',newline='') as f:\n"
        "  w=csv.writer(f); w.writerow(['total']); w.writerow([total])\n"
        "print(total)\n"
    )
    inv = stack.invoker.invoke(
        "code.exec",
        {
            "source": source,
            "run_id": str(run_id),
            "profile_id": str(profile),
            "project_id": str(project),
        },
        idempotency_key="lot4-csv-calc",
    )
    assert inv.output["ok"] is True
    assert "60" in inv.output["stdout"]
    assert inv.output.get("files_changed")
    assert inv.output.get("assets")  # registered on server

    # Archive via declared host command
    zip_inv = stack.invoker.invoke(
        "host.command",
        {
            "command": "zip",
            "argv": ["out.zip", "out.csv"],
            "run_id": str(run_id),
            "profile_id": str(profile),
            "project_id": str(project),
        },
        idempotency_key="lot4-zip",
    )
    assert zip_inv.output["ok"] is True
    assert any(f["path"] == "out.zip" for f in zip_inv.output.get("files") or [])

    # Download octets from durable attachment store (restart simulation)
    csv_assets = [
        a for a in inv.output["assets"] if str(a.get("filename", "")).endswith(".csv")
    ]
    assert csv_assets, inv.output["assets"]
    asset_id = csv_assets[0]["id"]
    attachments2 = AttachmentService(
        store=store, object_store=objects, root=tmp_path / "att"
    )
    record, blob = attachments2.download(__import__("uuid").UUID(asset_id), actor=profile)
    assert record.content_hash
    assert record.filename.endswith(".csv")
    assert b"60" in blob
    assert record.provenance.get("run_id") == str(run_id)

    receipt = stack.ledger.get("lot4-csv-calc")
    assert receipt is not None and receipt.status == "succeeded"

    # Canvas version survives shared store restart
    art, ver = artifacts.create(
        profile_id=profile,
        title="notes.py",
        content="x=1\n",
        kind=ArtifactKind.CODE,
        language="python",
        conversation_id=uuid4(),
    )
    artifacts.add_version(
        artifact_id=art.id, actor=profile, content="x=2\n", summary="edit"
    )
    artifacts2 = ArtifactManager(store=objects, artifact_store=artifact_store)
    body = artifacts2.read_content(art.id, actor=profile).decode()
    assert "x=2" in body


def test_canvas_pin_persisted_for_next_turn(tmp_path: Path):
    store = InMemoryArtifactStore()
    objects = LocalObjectStore(root=tmp_path / "obj")
    artifacts = ArtifactManager(store=objects, artifact_store=store)
    attachments = AttachmentService(store=InMemoryAttachmentStore(), root=tmp_path / "att")
    svc = ConversationService(artifacts=artifacts, attachments=attachments)
    profile, _ = svc.bootstrap_profile(email="c@ex.com", display_name="C")
    project = svc.create_project(owner_profile_id=profile.id, name="P")
    conv = svc.create_conversation(
        profile_id=profile.id, project_id=project.id, title="t"
    )
    art, _ = svc.artifacts.create(
        profile_id=profile.id,
        title="canvas.py",
        content="print(1)\n",
        kind=ArtifactKind.CODE,
        conversation_id=conv.id,
        language="python",
    )
    ver = svc.artifacts.add_version(
        artifact_id=art.id, actor=profile.id, content="print(2)\n", summary="edit"
    )
    pin = svc.note_canvas_edit(
        artifact_id=art.id,
        actor=profile.id,
        version=ver.version,
        conversation_id=conv.id,
    )
    assert pin["version"] == ver.version

    # Simulate restart: new service, same durable stores.
    svc2 = ConversationService(
        artifacts=ArtifactManager(store=objects, artifact_store=store),
        attachments=attachments,
    )
    pending = svc2.pending_canvas_pins(conv.id)
    assert pending and pending[0]["version"] == ver.version
    consumed = svc2.consume_canvas_pins(conv.id)
    assert consumed and consumed[0]["artifact_id"] == str(art.id)
    assert svc2.pending_canvas_pins(conv.id) == []


def test_exec_interrupt_timeout_and_budget(tmp_path: Path):
    ws = RunWorkspace(
        root=tmp_path / "ws",
        profile_id=uuid4(),
        max_executions=2,
        limits=__import__(
            "double_miroir.sandboxd.limits", fromlist=["ResourceLimits"]
        ).ResourceLimits(wall_seconds=0.4, cpu_seconds=1),
    )
    out = ws.run_python("import time\ntime.sleep(5)\n")
    assert out["ok"] is False
    assert out["timed_out"] is True
    ws.run_python("print(1)\n")
    with pytest.raises(WorkspaceExecError, match="budget"):
        ws.run_python("print(2)\n")


def test_undeclared_host_command_refused(tmp_path: Path):
    stack = build_execution_tool_stack(workspace_root=tmp_path / "ws", allow_demo_exec=True)
    inv = stack.invoker.invoke(
        "host.command",
        {
            "command": "curl",
            "argv": ["https://example.com"],
            "run_id": str(uuid4()),
            "profile_id": str(uuid4()),
        },
        idempotency_key="lot4-curl-deny",
    )
    assert inv.output["ok"] is False
    assert "allowlist" in inv.output["error"].lower() or "not in declared" in inv.output[
        "error"
    ]


def test_http_preview_download_save_to_project(tmp_path: Path, monkeypatch):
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
    account, profile, token = auth.register(
        email="lot4@localhost",
        display_name="Lot4",
        password="secret-lot4",
    )
    svc = ConversationService(
        auth=auth, attachments=attachments, artifacts=artifacts
    )
    svc.workspace.ensure_account_profile(account, profile)
    del token
    project = svc.create_project(owner_profile_id=profile.id, name="Assets")
    record = attachments.upload(
        actor=profile.id,
        profile_id=profile.id,
        filename="result.csv",
        content=b"total\n60\n",
        content_type="text/csv",
        project_id=None,
        provenance={"origin": "code.exec", "run_id": str(uuid4())},
    )
    client = TestClient(create_app(svc))
    login = client.post(
        "/auth/login",
        json={"email": "lot4@localhost", "password": "secret-lot4"},
    )
    assert login.status_code == 200
    token = login.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    prev = client.get(f"/attachments/{record.id}/preview", headers=headers)
    assert prev.status_code == 200
    body = prev.json()
    assert body["validated"] is True
    assert body["digest"] == record.content_hash
    assert body["mime"] == "text/csv"
    assert "60" in body["content"]

    dl = client.get(f"/attachments/{record.id}/download", headers=headers)
    assert dl.status_code == 200
    assert dl.content == b"total\n60\n"
    assert dl.headers.get("x-content-hash") == record.content_hash

    saved = client.post(
        f"/attachments/{record.id}/save-to-project",
        headers=headers,
        json={"project_id": str(project.id)},
    )
    assert saved.status_code == 200
    assert saved.json()["source"]["ref_id"] == str(record.id)

    iso = client.get("/isolation", headers=headers)
    assert iso.status_code == 200
    assert iso.json()["network"] in {"closed_by_default", "policy_disabled_not_netns"}


def test_extract_python_source_fence():
    src = extract_python_source("Calcule:\n```python\nprint(1+2)\n```\nmerci")
    assert "print(1+2)" in src


def test_replay_under_idempotency_key(tmp_path: Path):
    stack = build_execution_tool_stack(workspace_root=tmp_path / "ws", allow_demo_exec=True)
    payload = {
        "source": "print('once')\n",
        "run_id": str(uuid4()),
        "profile_id": str(uuid4()),
    }
    a = stack.invoker.invoke("code.exec", payload, idempotency_key="replay-1")
    b = stack.invoker.invoke("code.exec", payload, idempotency_key="replay-1")
    assert a.output["ok"] and b.output.get("ok") is not False
    # Duplicate receipt path — same key, same payload.
    receipt = stack.ledger.get("replay-1")
    assert receipt is not None
