"""Contre-audit lot 2 — rail projet, finalisation distincte, SSE reprise, wait async."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http import create_app
from double_miroir.adapters.providers.base import (
    CompatibilityPack,
    CompletionRequest,
    CompletionResult,
    ProviderCapabilities,
    StreamChunk,
)
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import PACK as ALPHA_PACK
from double_miroir.app.conversation import ConversationService
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.generation.outcome import (
    CompletionOutcome,
    outcome_from_finish,
    terminal_state_for_outcome,
)
from double_miroir.domain.states import RunState


def _svc(gateway: ProviderGateway | None = None) -> ConversationService:
    return ConversationService(
        gateway=gateway or ProviderGateway(register_http=False),
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        ),
    )


class _FinishProvider:
    """Mock that streams a short reply then ends with a chosen finish_reason."""

    def __init__(self, finish_reason: str, *, emit_done: bool = True) -> None:
        self._pack = CompatibilityPack(
            provider="mock-finish",
            model="finish-probe",
            capabilities=ProviderCapabilities(streaming=True, tools=False, context_tokens=4096),
            prompt_adaptation=ALPHA_PACK.prompt_adaptation,
        )
        self.finish_reason = finish_reason
        self.emit_done = emit_done
        self.calls = 0

    @property
    def pack(self) -> CompatibilityPack:
        return self._pack

    def complete(self, request: CompletionRequest) -> CompletionResult:
        return CompletionResult(text="x", usage={"output_tokens": 1}, finish_reason=self.finish_reason)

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
        yield StreamChunk(text="frag ", index=0, done=False)
        yield StreamChunk(text="one", index=1, done=False)
        if cancel_check and cancel_check():
            return
        if self.emit_done:
            yield StreamChunk(
                text="",
                index=2,
                done=True,
                usage={"output_tokens": 2},
                finish_reason=self.finish_reason,
            )
        # else: premature EOF — no terminal chunk


class _SlowTwoFragmentProvider:
    """Two slow fragments; counts HTTP-equivalent stream invocations."""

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
        yield StreamChunk(text="un ", index=0, done=False)
        self.gate.set()
        time.sleep(self.delay)
        if cancel_check and cancel_check():
            return
        yield StreamChunk(text="deux", index=1, done=False)
        time.sleep(self.delay)
        yield StreamChunk(
            text="",
            index=2,
            done=True,
            usage={"output_tokens": 2},
            finish_reason="stop",
        )


def test_app_js_force_new_keeps_active_project():
    """Static guard: forceNew must resolve state.projectId, not jump to Personal."""
    js = Path("src/double_miroir/adapters/http/static/app.js").read_text(encoding="utf-8")
    assert '$("#btn-new-chat").addEventListener("click",()=>newChat(state.projectId))' in js
    assert '$("#project-new-chat").addEventListener("click",()=>newChat(state.managedProjectId))' in js
    assert "project_id:temporary?null:(projectId||null)" in js
    assert "resolveProjectForWorkspace" not in js
    html = Path("src/double_miroir/adapters/http/static/index.html").read_text(encoding="utf-8")
    assert 'id="chat-input"' in html
    assert "<textarea" in html
    assert "Configurer un modèle" in html
    assert 'id="composer-attach-list"' in html


@pytest.mark.parametrize(
    "finish,expected_state,expected_outcome",
    [
        ("stop", RunState.COMPLETE, CompletionOutcome.COMPLETE),
        ("length", RunState.OUTPUT_LIMITED, CompletionOutcome.LIMIT),
        ("refusal", RunState.REFUSED, CompletionOutcome.REFUSE),
        ("interrupted", RunState.CANCELLED, CompletionOutcome.CANCEL),
        ("error", RunState.FAILED, CompletionOutcome.ERROR),
    ],
)
def test_finish_reasons_map_to_exact_terminals(finish, expected_state, expected_outcome):
    assert outcome_from_finish(finish) is expected_outcome
    assert terminal_state_for_outcome(expected_outcome) is expected_state
    gateway = ProviderGateway(register_http=False)
    provider = _FinishProvider(finish)
    gateway.register(provider)
    svc = _svc(gateway)
    profile, _ = svc.bootstrap_profile(email=f"{finish}@ex.com", display_name="F")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content=f"probe {finish}",
        provider="mock-finish",
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    final = svc.get_run(run.id)
    assert final.state is expected_state
    working = svc.orchestrator.working_memory(run.id)
    assert working.get("completion_outcome") == expected_outcome.value
    assert working.get("finish_reason") == finish
    # COMPLETE only when stop; others keep a visible fragment when text exists.
    msgs = svc.list_messages(conv.id, actor=profile.id)
    assistant = [m for m in msgs if m.role.value == "assistant"]
    assert len(assistant) == 1
    assert "frag" in assistant[0].content


def test_premature_eof_is_cancelled_not_complete():
    gateway = ProviderGateway(register_http=False)
    provider = _FinishProvider("stop", emit_done=False)
    gateway.register(provider)
    svc = _svc(gateway)
    profile, _ = svc.bootstrap_profile(email="eof@ex.com", display_name="E")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="eof",
        provider="mock-finish",
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    assert svc.get_run(run.id).state is RunState.CANCELLED
    assert svc.orchestrator.working_memory(run.id).get("finish_reason") == "interrupted"


def test_sciences_personnel_thread_stays_in_project():
    """Recette : Sciences → fil + pièces ; Personnel ; retour Sciences."""
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    svc = _svc()
    app = create_app(svc)
    client = TestClient(app)
    auth = client.post(
        "/auth/register",
        json={
            "email": f"rail-{uuid4().hex[:8]}@ex.com",
            "display_name": "Rail",
            "password": "password123",
        },
    )
    assert auth.status_code in {200, 201}
    headers = {"Authorization": f"Bearer {auth.json()['token']}"}

    sciences = client.post(
        "/projects", json={"name": "Sciences", "instructions": "labo"}, headers=headers
    ).json()
    personal = client.post(
        "/projects", json={"name": "Personnel", "instructions": ""}, headers=headers
    ).json()
    assert sciences["id"] != personal["id"]

    conv = client.post(
        "/conversations",
        json={"project_id": sciences["id"], "title": "Nouveau chat"},
        headers=headers,
    )
    assert conv.status_code in {200, 201}
    conv_body = conv.json()
    assert conv_body["project_id"] == sciences["id"]

    files = [
        ("file", ("a.txt", b"alpha doc", "text/plain")),
        ("file", ("b.txt", b"beta doc", "text/plain")),
    ]
    up = client.post(
        "/attachments",
        headers=headers,
        data={"project_id": sciences["id"]},
        files=files,
    )
    assert up.status_code == 201
    rows = up.json().get("attachments") or []
    assert len(rows) == 2
    for row in rows:
        assert row["project_id"] == sciences["id"]

    # Switch away then back — conversation still belongs to Sciences.
    listed = client.get("/conversations", headers=headers).json()["conversations"]
    hit = next(c for c in listed if c["id"] == conv_body["id"])
    assert hit["project_id"] == sciences["id"]

    # Personal gets its own empty new thread without moving Sciences docs.
    personal_conv = client.post(
        "/conversations",
        json={"project_id": personal["id"], "title": "Nouveau chat"},
        headers=headers,
    ).json()
    assert personal_conv["project_id"] == personal["id"]
    assert personal_conv["id"] != conv_body["id"]

    attach_list = client.get("/attachments", headers=headers).json()["attachments"]
    science_ids = {r["id"] for r in rows}
    still = [a for a in attach_list if a["id"] in science_ids]
    assert len(still) == 2
    assert all(a["project_id"] == sciences["id"] for a in still)


def test_sse_replay_single_inference_two_subscribers():
    """Deux lecteurs SSE + reprise curseur : une seule inférence."""
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    gateway = ProviderGateway(register_http=False)
    slow = _SlowTwoFragmentProvider(delay=0.08)
    gateway.register(slow)
    svc = _svc(gateway)
    app = create_app(svc)
    client = TestClient(app)
    auth = client.post(
        "/auth/register",
        json={
            "email": f"sse-{uuid4().hex[:8]}@ex.com",
            "display_name": "S",
            "password": "password123",
        },
    )
    headers = {"Authorization": f"Bearer {auth.json()['token']}"}
    conv = client.post("/conversations", json={"title": "slow"}, headers=headers).json()
    posted = client.post(
        f"/conversations/{conv['id']}/messages",
        json={"content": "go", "provider": "mock-slow"},
        headers=headers,
    )
    assert posted.status_code in {200, 201}, posted.text
    run_id = posted.json()["run"]["id"]
    stream_url = posted.json()["stream_url"]

    # Wait until first fragment is produced.
    assert slow.gate.wait(timeout=2.0)

    # First subscriber reads some events then disconnects (reload mid-stream).
    with client.stream("GET", f"{stream_url}?cursor=0", headers=headers) as resp:
        assert resp.status_code == 200
        buf = ""
        for chunk in resp.iter_text():
            buf += chunk
            if "un " in buf:
                break

    # Second tab / reload with cursor — still one provider.stream call.
    with client.stream("GET", f"{stream_url}?cursor=1", headers=headers) as resp2:
        body = "".join(resp2.iter_text())
    assert "run.completed" in body or "deux" in body
    assert slow.calls == 1

    # Stop button: cancel remains available while non-terminal.
    run = svc.get_run(__import__("uuid").UUID(run_id))
    if run.state not in {
        RunState.COMPLETE,
        RunState.CANCELLED,
        RunState.FAILED,
        RunState.OUTPUT_LIMITED,
        RunState.REFUSED,
        RunState.BUDGET_EXCEEDED,
    }:
        cancelled = client.post(f"/runs/{run_id}/cancel", headers=headers)
        assert cancelled.status_code in {200, 201}


def test_wait_one_is_async_and_allows_concurrent_journal_read():
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    gateway = ProviderGateway(register_http=False)
    slow = _SlowTwoFragmentProvider(delay=0.12)
    gateway.register(slow)
    svc = _svc(gateway)
    app = create_app(svc)
    client = TestClient(app)
    auth = client.post(
        "/auth/register",
        json={
            "email": f"wait-{uuid4().hex[:8]}@ex.com",
            "display_name": "W",
            "password": "password123",
        },
    )
    session = auth.json()["token"]
    # Mint API token (session alone is not enough for /v1/turns scopes in some paths).
    tok = client.post(
        "/api/tokens",
        headers={"Authorization": f"Bearer {session}"},
        json={"name": "wait-probe", "scopes": {"providers": ["mock-slow", "mock-alpha"]}},
    )
    assert tok.status_code == 201, tok.text
    headers = {"Authorization": f"Bearer {tok.json()['secret']}"}

    src = Path("src/double_miroir/adapters/http/app.py").read_text(encoding="utf-8")
    assert "await asyncio.sleep(0.05)" in src
    wait_block = src.split("async def v1_get_turn")[1].split("async def v1_cancel_turn")[0]
    assert "time.sleep(0.05)" not in wait_block

    turn = client.post(
        "/v1/turns",
        json={
            "content": "wait me",
            "provider": "mock-slow",
            "idempotency_key": str(uuid4()),
        },
        headers=headers,
    )
    assert turn.status_code == 201, turn.text
    turn_id = turn.json()["turn_id"]

    results: list[int] = []

    def _wait() -> None:
        r = client.get(f"/v1/turns/{turn_id}?wait=1", headers=headers)
        results.append(r.status_code)

    t = threading.Thread(target=_wait)
    t.start()
    # Concurrent journal read must succeed while wait yields the event loop.
    time.sleep(0.05)
    with client.stream(
        "GET", f"/v1/turns/{turn_id}/events?cursor=0", headers=headers
    ) as ev:
        assert ev.status_code == 200
        # Drain a bit then leave — proves journal readable under wait=1.
        for i, _chunk in enumerate(ev.iter_text()):
            if i > 2:
                break
    t.join(timeout=35)
    assert not t.is_alive()
    assert results and results[0] == 200
