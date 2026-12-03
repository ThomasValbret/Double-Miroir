"""Partie II §7 — rail SSE / sorties durables / turns async / temporary."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http import create_app
from double_miroir.adapters.http.app import content_disposition_attachment
from double_miroir.adapters.persistence.attachment_store import InMemoryAttachmentStore
from double_miroir.adapters.persistence.object_store import LocalObjectStore
from double_miroir.adapters.providers.base import (
    CompatibilityPack,
    CompletionRequest,
    CompletionResult,
    ProviderCapabilities,
    StreamChunk,
)
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import PACK as ALPHA_PACK
from double_miroir.app.attachments import AttachmentService
from double_miroir.app.conversation import ConversationService
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.intake import _heuristic_intent
from double_miroir.app.exec.workspace import RunWorkspace
from double_miroir.app.tools.execution import build_execution_tool_stack
from double_miroir.app.tools.execution_allowlist import CODE_ANNOUNCED_TOOLS
from double_miroir.domain.states import RunState
from double_miroir.sandboxd.isolation import generated_code_execution_status


def _svc(gateway: ProviderGateway | None = None, **kwargs: Any) -> ConversationService:
    return ConversationService(
        gateway=gateway or ProviderGateway(register_http=False),
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        ),
        **kwargs,
    )


class _SlowTwoFragmentProvider:
    def __init__(self, *, delay: float = 0.05) -> None:
        self._pack = CompatibilityPack(
            provider="mock-slow",
            model="slow-two",
            capabilities=ProviderCapabilities(streaming=True, tools=False, context_tokens=4096),
            prompt_adaptation=ALPHA_PACK.prompt_adaptation,
        )
        self.delay = delay
        self.calls = 0
        self.gate = threading.Event()

    @property
    def pack(self) -> CompatibilityPack:
        return self._pack

    def complete(self, request: CompletionRequest) -> CompletionResult:
        return CompletionResult(text="slow", usage={"output_tokens": 1}, finish_reason="stop")

    def stream(
        self,
        messages: list[dict[str, str]],
        *,
        cancel_check: Callable[[], bool] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> Iterator[StreamChunk]:
        del messages, temperature, max_tokens, tools, tool_choice, options
        self.calls += 1
        yield StreamChunk(text="préfixe ", index=0, done=False)
        self.gate.set()
        time.sleep(self.delay)
        if cancel_check and cancel_check():
            return
        yield StreamChunk(text="suffixe", index=1, done=False)
        time.sleep(self.delay)
        yield StreamChunk(
            text="",
            index=2,
            done=True,
            usage={"output_tokens": 2},
            finish_reason="stop",
        )


def test_app_js_sse_resume_keeps_prefix_or_replays():
    js = Path("src/double_miroir/adapters/http/static/app.js").read_text(encoding="utf-8")
    assert "dataset.streamedText" in js
    assert "hasPrefix" in js or "streamedText" in js
    assert "No cross-thread writes" in js or "cross-thread" in js
    assert "opts.resume" in js or "resume: true" in js
    # Fin erreur ≠ COMPLETE à la relecture
    assert 'st === "COMPLETE"' in js


def test_sse_prefix_suffix_replay_single_inference():
    """Reprise curseur 0 rejoue préfixe+suffixe ; une seule inférence."""
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    gateway = ProviderGateway(register_http=False)
    slow = _SlowTwoFragmentProvider(delay=0.06)
    gateway.register(slow)
    svc = _svc(gateway)
    app = create_app(svc)
    client = TestClient(app)
    auth = client.post(
        "/auth/register",
        json={
            "email": f"rail-{uuid4().hex[:8]}@ex.com",
            "display_name": "R",
            "password": "password123",
        },
    )
    headers = {"Authorization": f"Bearer {auth.json()['token']}"}
    conv = client.post("/conversations", json={"title": "sse"}, headers=headers).json()
    posted = client.post(
        f"/conversations/{conv['id']}/messages",
        json={"content": "go", "provider": "mock-slow"},
        headers=headers,
    )
    assert posted.status_code in {200, 201}, posted.text
    run_id = posted.json()["run"]["id"]
    stream_url = posted.json()["stream_url"]
    assert slow.gate.wait(timeout=2.0)

    def _has_prefix(blob: str) -> bool:
        return "préfixe" in blob or "pr\\u00e9fixe" in blob or "pr\u00e9fixe" in blob

    # Mid-stream reader (first tab) sees prefix.
    with client.stream("GET", f"{stream_url}?cursor=0", headers=headers) as resp:
        buf = ""
        for chunk in resp.iter_text():
            buf += chunk
            if _has_prefix(buf):
                break
    assert _has_prefix(buf)

    # Reload / second subscriber replays from 0 — prefix+suffix, still 1 inference.
    with client.stream("GET", f"{stream_url}?cursor=0", headers=headers) as resp2:
        body = "".join(resp2.iter_text())
    assert _has_prefix(body)
    assert "suffixe" in body or "run.completed" in body
    assert slow.calls == 1

    # Wait terminal then re-read: committed message, not a second stream call.
    deadline = time.time() + 5
    while time.time() < deadline:
        st = svc.get_run(__import__("uuid").UUID(run_id)).state
        if st in {
            RunState.COMPLETE,
            RunState.FAILED,
            RunState.CANCELLED,
            RunState.OUTPUT_LIMITED,
            RunState.REFUSED,
        }:
            break
        time.sleep(0.05)
    msgs = client.get(f"/conversations/{conv['id']}/messages", headers=headers).json()
    assistant = [m for m in msgs["messages"] if m["role"] == "assistant"]
    assert assistant
    assert "préfixe" in assistant[-1]["content"]
    assert "suffixe" in assistant[-1]["content"]
    # Badge = modèle réel du run (pas le composeur).
    assert assistant[-1].get("provider") == "mock-slow"
    assert assistant[-1].get("model")
    assert slow.calls == 1


def test_error_finish_not_complete_on_reread():
    gateway = ProviderGateway(register_http=False)

    class _Err( _SlowTwoFragmentProvider):
        def stream(self, messages, **kwargs):  # type: ignore[no-untyped-def]
            self.calls += 1
            yield StreamChunk(text="oops ", index=0, done=False)
            yield StreamChunk(
                text="", index=1, done=True, usage={"output_tokens": 1}, finish_reason="error"
            )

    err = _Err(delay=0.01)
    # Fix pack provider name for register
    err._pack = CompatibilityPack(
        provider="mock-err",
        model="err-one",
        capabilities=ProviderCapabilities(streaming=True, tools=False, context_tokens=4096),
        prompt_adaptation=ALPHA_PACK.prompt_adaptation,
    )
    gateway.register(err)
    svc = _svc(gateway)
    profile, _ = svc.bootstrap_profile(email="err@ex.com", display_name="E")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="boom",
        provider="mock-err",
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    final = svc.get_run(run.id)
    assert final.state is RunState.FAILED
    assert final.state is not RunState.COMPLETE
    msgs = svc.list_messages(conv.id, actor=profile.id)
    assistant = [m for m in msgs if m.role.value == "assistant"]
    assert assistant
    assert "oops" in assistant[0].content


def test_explain_without_launch_zero_effect(tmp_path: Path):
    intent = _heuristic_intent("Explique ce script python sans le lancer:\n```python\nopen('x','w').write('nope')\n```")
    assert intent.code is False
    assert intent.effect in {"absent", "negated"}
    assert "code.exec" not in intent.tool_names()

    stack = build_execution_tool_stack(
        workspace_root=tmp_path / "ws",
        allow_demo_exec=True,
    )
    # Heuristic path: chat would not auto-run code.exec — assert no side effect file.
    assert not (tmp_path / "ws").exists() or not any((tmp_path / "ws").rglob("x"))


def test_unicode_content_disposition_and_download(tmp_path: Path):
    header = content_disposition_attachment("café-東京.csv")
    assert "filename=" in header
    assert "filename*=UTF-8''" in header
    assert "caf" in header or "download" in header
    encoded = header.split("filename*=UTF-8''", 1)[1]
    assert "東京" in unquote(encoded) or "%E6%9D%B1%E4%BA%AC" in encoded

    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    store = InMemoryAttachmentStore()
    objects = LocalObjectStore(root=tmp_path / "objects")
    attachments = AttachmentService(store=store, object_store=objects, root=tmp_path / "att")
    svc = _svc(attachments=attachments)
    app = create_app(svc)
    client = TestClient(app)
    auth = client.post(
        "/auth/register",
        json={
            "email": f"cd-{uuid4().hex[:8]}@ex.com",
            "display_name": "CD",
            "password": "password123",
        },
    )
    headers = {"Authorization": f"Bearer {auth.json()['token']}"}
    profile_id = auth.json()["profile"]["id"]
    up = attachments.upload(
        actor=__import__("uuid").UUID(profile_id),
        profile_id=__import__("uuid").UUID(profile_id),
        filename="résumé-日本語.csv",
        content="total,note\n60,café\n".encode("utf-8"),
        content_type="text/csv",
        provenance={"run_id": str(uuid4()), "origin": "code.exec"},
    )
    dl = client.get(f"/attachments/{up.id}/download", headers=headers)
    assert dl.status_code == 200
    cd = dl.headers.get("content-disposition") or ""
    assert "filename*=UTF-8''" in cd
    assert dl.headers.get("x-content-hash") == up.content_hash
    assert "60" in dl.content.decode("utf-8")


def test_process_cancel_kills_subprocess(tmp_path: Path):
    ws = RunWorkspace(root=tmp_path / "ws", profile_id=uuid4(), run_id=uuid4())
    started = threading.Event()
    results: list[dict[str, Any]] = []

    def _run() -> None:
        started.set()
        results.append(
            ws.run_python("import time\ntime.sleep(8)\nprint('late')\n")
        )

    t = threading.Thread(target=_run)
    t.start()
    assert started.wait(timeout=2.0)
    time.sleep(0.15)
    assert ws.cancel_active() is True
    t.join(timeout=5.0)
    assert not t.is_alive()
    assert results and (results[0].get("cancelled") is True or results[0].get("ok") is False)


def test_schema_invalid_tool_refused():
    stack = build_execution_tool_stack(allow_demo_exec=True)
    inv = stack.invoker.invoke(
        "host.command",
        {},  # missing required "command"
        idempotency_key="schema-miss",
        allowed_tools=frozenset(CODE_ANNOUNCED_TOOLS),
    )
    assert inv.output["refused"] is True
    assert inv.output["reason"] == "schema_invalid"


def test_unavailable_without_os_backend():
    gen = generated_code_execution_status()
    if gen["status"] != "available":
        stack = build_execution_tool_stack(allow_demo_exec=False)
        inv = stack.invoker.invoke(
            "code.exec",
            {"source": "print(1)\n", "run_id": str(uuid4()), "profile_id": str(uuid4())},
            idempotency_key="no-demo",
            allowed_tools=frozenset(CODE_ANNOUNCED_TOOLS),
        )
        assert inv.output.get("ok") is False
        assert inv.output.get("status") == "unavailable" or "unavailable" in str(
            inv.output.get("error") or ""
        )


def test_v1_turns_temporary_and_wait_async():
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    svc = _svc()
    app = create_app(svc)
    client = TestClient(app)
    auth = client.post(
        "/auth/register",
        json={
            "email": f"tmp-{uuid4().hex[:8]}@ex.com",
            "display_name": "T",
            "password": "password123",
        },
    )
    session = auth.json()["token"]
    tok = client.post(
        "/api/tokens",
        headers={"Authorization": f"Bearer {session}"},
        json={
            "name": "rights",
            "scopes": {"providers": ["mock-alpha"], "efforts": ["auto"]},
            "ttl_hours": 1,
        },
    )
    assert tok.status_code == 201, tok.text
    secret = tok.json()["secret"]
    headers = {"Authorization": f"Bearer {secret}"}

    src = Path("src/double_miroir/adapters/http/app.py").read_text(encoding="utf-8")
    wait_block = src.split("async def v1_get_turn")[1].split("async def v1_cancel_turn")[0]
    assert "await asyncio.sleep(0.05)" in wait_block
    assert "time.sleep(0.05)" not in wait_block

    turn = client.post(
        "/v1/turns",
        json={
            "content": "bonjour temporaire",
            "provider": "mock-alpha",
            "temporary": True,
            "idempotency_key": str(uuid4()),
        },
        headers=headers,
    )
    assert turn.status_code == 201, turn.text
    body = turn.json()
    assert body.get("temporary") is True
    turn_id = body["turn_id"]
    conv = svc.workspace.get_conversation(
        __import__("uuid").UUID(body["conversation_id"]),
        actor=__import__("uuid").UUID(auth.json()["profile"]["id"]),
    )
    assert conv.temporary is True

    r = client.get(f"/v1/turns/{turn_id}?wait=1", headers=headers)
    assert r.status_code == 200
    assert "result" in r.json()
