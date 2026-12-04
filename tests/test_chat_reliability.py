"""Regressions for premier chat fiable (admission, SSE reader, seed/login)."""

from __future__ import annotations

import os
import threading
import time
from uuid import UUID, uuid4

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http import create_app
from double_miroir.adapters.http.sse import format_sse
from double_miroir.app.compose import compose_service
from double_miroir.app.conversation import ConversationService
from double_miroir.domain.entities import RunEvent
from double_miroir.domain.errors import DomainError
from double_miroir.domain.states import RunState


def test_sse_frames_are_default_message_events():
    event = RunEvent(run_id=uuid4(), seq=3, event_type="message.token", payload={"text": "hi"})
    frame = format_sse(event)
    assert "event: message.token" not in frame
    assert "data: " in frame
    assert '"event_type": "message.token"' in frame
    assert frame.startswith("id: 3\n")


def test_unknown_provider_does_not_orphan_user_message():
    svc = ConversationService()
    profile, _ = svc.bootstrap_profile(email="u@ex.com", display_name="U")
    conv = svc.create_conversation(profile_id=profile.id)
    with pytest.raises(DomainError, match="unknown provider"):
        svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content="hello",
            provider="does-not-exist",
        )
    assert svc.list_messages(conv.id, actor=profile.id) == []


def test_idempotent_send_returns_same_run():
    svc = ConversationService()
    profile, _ = svc.bootstrap_profile(email="idem@ex.com", display_name="I")
    conv = svc.create_conversation(profile_id=profile.id)
    key = "idem-1"
    run1, msg1 = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="ping",
        provider="mock-alpha",
        idempotency_key=key,
    )
    run2, msg2 = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="ping",
        provider="mock-alpha",
        idempotency_key=key,
    )
    assert run1.id == run2.id
    assert msg1.id == msg2.id
    assert len(svc.list_messages(conv.id, actor=profile.id)) == 1


def test_main_request_keeps_original_user_wording():
    svc = ConversationService()
    profile, _ = svc.bootstrap_profile(email="raw@ex.com", display_name="R")
    conv = svc.create_conversation(profile_id=profile.id)
    # Seed a prior turn so rewrite would normally fire.
    run0, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="bonjour",
        provider="mock-alpha",
    )
    list(svc.stream_run(run0.id))
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="et la couleur?",
        provider="mock-alpha",
    )
    list(svc.stream_run(run.id))
    working = svc.orchestrator.working_memory(run.id)
    assert working["raw_user_message"] == "et la couleur?"
    messages = working.get("provider_messages") or []
    current = [m for m in messages if m.get("layer") == "current"]
    assert current and current[-1]["content"] == "et la couleur?"


def test_sse_second_subscriber_does_not_double_finalize():
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    svc = ConversationService()
    app = create_app(svc)
    client = TestClient(app)
    auth = client.post(
        "/auth/register",
        json={"email": "sse2@ex.com", "display_name": "S", "password": "test-password-123"},
    ).json()
    headers = {"Authorization": f"Bearer {auth['token']}"}
    project = client.post("/projects", json={"name": "p"}, headers=headers).json()
    conv = client.post(
        "/conversations",
        json={"project_id": project["id"], "title": "t"},
        headers=headers,
    ).json()
    created = client.post(
        f"/conversations/{conv['id']}/messages",
        json={"content": "ping", "provider": "mock-alpha"},
        headers=headers,
    ).json()
    run_id = created["run"]["id"]

    bodies: list[str] = []

    def _consume() -> None:
        with client.stream("GET", f"/runs/{run_id}/events?cursor=0", headers=headers) as resp:
            bodies.append(b"".join(resp.iter_bytes()).decode())

    t1 = threading.Thread(target=_consume)
    t2 = threading.Thread(target=_consume)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert t1.is_alive() is False and t2.is_alive() is False

    run = svc.get_run(__import__("uuid").UUID(run_id))
    assert run.state is RunState.COMPLETE
    assert run.assistant_message_id is not None
    events = svc.events_since(__import__("uuid").UUID(run_id), 0)
    completed = [e for e in events if e.event_type == "run.completed"]
    assistants = [e for e in events if e.event_type == "message.assistant_committed"]
    assert len(completed) == 1
    assert len(assistants) == 1
    assert any("run.completed" in b for b in bodies)
    messages = svc.list_messages(__import__("uuid").UUID(conv["id"]), actor=__import__("uuid").UUID(auth["profile"]["id"]))
    assert sum(1 for m in messages if m.role.value == "assistant") == 1


def test_seed_admin_shared_store_login_and_chat_persist():
    from helpers_ci import require_database_url

    dsn = require_database_url()
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    email = f"admin-{uuid4().hex[:8]}@localhost"
    password = "change-me-now"

    svc1 = compose_service(database_url=dsn)
    account1, profile1 = svc1.auth.seed_admin(email=email, password=password, display_name="Admin")
    svc1.workspace.ensure_account_profile(account1, profile1)

    svc2 = compose_service(database_url=dsn)
    account2, profile2 = svc2.auth.seed_admin(email=email, password=password, display_name="Admin")
    assert account2.id == account1.id
    assert profile2.id == profile1.id

    svc_http = compose_service(database_url=dsn)
    app = create_app(svc_http)
    client = TestClient(app)
    login = client.post(
        "/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    token = login.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    project = client.post("/projects", json={"name": "Personal"}, headers=headers).json()
    conv = client.post(
        "/conversations",
        json={"project_id": project["id"], "title": "t1"},
        headers=headers,
    ).json()
    created = client.post(
        f"/conversations/{conv['id']}/messages",
        json={"content": "hello pg", "provider": "mock-alpha"},
        headers=headers,
    ).json()
    run_id = created["run"]["id"]
    with client.stream("GET", f"/runs/{run_id}/events?cursor=0", headers=headers) as resp:
        body = b"".join(resp.iter_bytes()).decode()
    assert "run.completed" in body
    assert "message.token" in body

    # New process-equivalent service sees durable rows.
    svc3 = compose_service(database_url=dsn)
    app3 = create_app(svc3)
    client3 = TestClient(app3)
    login3 = client3.post("/auth/login", json={"email": email, "password": password})
    assert login3.status_code == 200
    headers3 = {"Authorization": f"Bearer {login3.json()['token']}"}
    msgs = client3.get(f"/conversations/{conv['id']}/messages", headers=headers3)
    assert msgs.status_code == 200
    roles = [m["role"] for m in msgs.json()["messages"]]
    assert roles.count("user") == 1
    assert roles.count("assistant") == 1


def test_sse_waits_for_durable_terminal_after_state_transition(monkeypatch):
    from double_miroir.adapters.http.app import _journal_event_stream
    from types import SimpleNamespace

    run_id = uuid4()
    journal = [RunEvent(run_id=run_id, seq=1, event_type="run.transition",
                        state=RunState.COMPLETE)]
    committed = RunEvent(run_id=run_id, seq=2, event_type="message.assistant_committed")
    terminal = RunEvent(run_id=run_id, seq=3, event_type="run.completed")
    svc = SimpleNamespace(events_since=lambda rid, cursor: [e for e in journal if e.seq > cursor],
                          get_run=lambda rid: SimpleNamespace(state=RunState.COMPLETE))
    sleeps = []
    def publish_after_poll(seconds):
        sleeps.append(seconds)
        assert len(sleeps) == 1, "terminal event was not recognized"
        journal.extend([committed, terminal])
    monkeypatch.setattr("double_miroir.adapters.http.app.time.sleep", publish_after_poll)
    frames = list(_journal_event_stream(svc, run_id, 0))
    assert len(frames) == 3
    assert "message.assistant_committed" in frames[1]
    assert "run.completed" in frames[2]
    assert list(_journal_event_stream(svc, run_id, 2)) == [frames[2]]
    assert list(_journal_event_stream(svc, run_id, 3)) == []
    assert len(sleeps) == 1
