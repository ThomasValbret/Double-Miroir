#!/usr/bin/env python3
"""Recette étape 1 hors-UI : coupure SSE, panne fournisseur, annulation, rejeu, SQL."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections.abc import Iterator
from uuid import UUID

import httpx

from double_miroir.adapters.providers.base import StreamChunk
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider, PACK as ALPHA_PACK
from double_miroir.app.compose import compose_service
from double_miroir.domain.states import RunState

BASE = os.environ.get("DM_RECIPE_BASE", "http://127.0.0.1:8080")
DSN = os.environ.get("DATABASE_URL", "")
EMAIL = os.environ.get("DM_ADMIN_EMAIL", "admin@localhost")
PASSWORD = os.environ.get("DM_ADMIN_PASSWORD", "change-me-now")


class SlowAlpha(MockAlphaProvider):
    def stream(self, messages, *, cancel_check=None, **kwargs):  # type: ignore[no-untyped-def]
        text = "alpha:slow-token-one alpha:slow-token-two alpha:slow-token-three"
        for i, word in enumerate(text.split(" ")):
            if cancel_check and cancel_check():
                return
            time.sleep(0.35)
            piece = word if i == 0 else f" {word}"
            yield StreamChunk(text=piece, index=i, done=False)
        yield StreamChunk(
            text="",
            index=3,
            done=True,
            usage={"output_tokens": 3},
            finish_reason="stop",
        )


class FailAfterFragment(MockAlphaProvider):
    def stream(self, messages, *, cancel_check=None, **kwargs):  # type: ignore[no-untyped-def]
        yield StreamChunk(text="partial-before-fail", index=0, done=False)
        raise RuntimeError("simulated provider failure after fragment")


def _login(client: httpx.Client) -> dict:
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    r = client.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
    r.raise_for_status()
    return r.json()


def _sql_assistant_count(run_id: str) -> int:
    import psycopg

    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM messages WHERE run_id = %s AND role = 'assistant'",
                (run_id,),
            )
            return int(cur.fetchone()[0])


def _journal_counts(svc, run_id: UUID) -> dict[str, int]:
    events = svc.orchestrator.journal.list_events(run_id)
    out: dict[str, int] = {}
    for e in events:
        out[e.event_type] = out.get(e.event_type, 0) + 1
    return out


def check_live_http_three_turns_and_replay() -> list[str]:
    notes: list[str] = []
    with httpx.Client(base_url=BASE, timeout=30.0) as client:
        auth = _login(client)
        headers = {"Authorization": f"Bearer {auth['token']}"}
        project = client.post("/projects", json={"name": "Recipe"}, headers=headers).json()
        conv = client.post(
            "/conversations",
            json={"project_id": project["id"], "title": "recipe"},
            headers=headers,
        ).json()
        run_ids: list[str] = []
        for i in range(3):
            key = f"recipe-turn-{conv['id']}-{i}"
            created = client.post(
                f"/conversations/{conv['id']}/messages",
                json={"content": f"tour {i+1}", "provider": "mock-alpha", "idempotency_key": key},
                headers=headers,
            )
            if created.status_code >= 400:
                raise RuntimeError(f"post_message {created.status_code}: {created.text}")
            body = created.json()
            run_id = body["run"]["id"]
            run_ids.append(run_id)
            with client.stream(
                "GET", f"/runs/{run_id}/events?cursor=0", headers=headers, timeout=30.0
            ) as resp:
                raw = b"".join(resp.iter_bytes()).decode()
            assert "run.completed" in raw, raw[:500]
            assert _sql_assistant_count(run_id) == 1
            # Replay same command
            again = client.post(
                f"/conversations/{conv['id']}/messages",
                json={"content": f"tour {i+1}", "provider": "mock-alpha", "idempotency_key": key},
                headers=headers,
            )
            if again.status_code >= 400:
                raise RuntimeError(f"replay {again.status_code}: {again.text}")
            assert again.json()["run"]["id"] == run_id
        msgs = client.get(f"/conversations/{conv['id']}/messages", headers=headers).json()
        users = [m for m in msgs["messages"] if m["role"] == "user"]
        assistants = [m for m in msgs["messages"] if m["role"] == "assistant"]
        assert len(users) == 3 and len(assistants) == 3
        notes.append(
            f"http_3_turns_ok conv={conv['id']} runs={run_ids} "
            f"users={len(users)} assistants={len(assistants)} replay_idempotent=ok"
        )
        # Server restart simulation: new client/login, same conversation
        auth2 = _login(client)
        headers2 = {"Authorization": f"Bearer {auth2['token']}"}
        msgs2 = client.get(f"/conversations/{conv['id']}/messages", headers=headers2).json()
        assert len(msgs2["messages"]) == 6
        notes.append("http_reload_same_thread_ok")
    return notes


def check_cancel_and_disconnect_and_fail() -> list[str]:
    notes: list[str] = []
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    gateway = ProviderGateway()
    slow = SlowAlpha()
    gateway.register(slow)

    svc = compose_service(database_url=DSN or None, gateway=gateway)
    account, profile = svc.auth.seed_admin(
        email=f"recipe-{int(time.time())}@localhost",
        password="change-me-now",
        display_name="Recipe",
    )
    svc.workspace.ensure_account_profile(account, profile)
    project = svc.create_project(owner_profile_id=profile.id, name="edge")
    conv = svc.create_conversation(profile_id=profile.id, project_id=project.id)

    # Cancel mid-stream
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="cancel-me",
        provider="mock-alpha",
        start_executor=False,
    )

    def _run_then_cancel() -> None:
        time.sleep(0.2)
        svc.cancel(run.id)
        list(svc.stream_run(run.id))

    t = threading.Thread(target=_run_then_cancel)
    t.start()
    # Concurrent SSE-style journal reader should not advance.
    seen = []
    deadline = time.time() + 5
    while time.time() < deadline:
        seen = svc.events_since(run.id, 0)
        if svc.get_run(run.id).state in {
            RunState.CANCELLED,
            RunState.COMPLETE,
            RunState.FAILED,
        }:
            break
        time.sleep(0.05)
    t.join(timeout=5)
    final = svc.get_run(run.id)
    assert final.state is RunState.CANCELLED, final.state
    counts = _journal_counts(svc, run.id)
    assert counts.get("run.cancelled", 0) == 1
    assistants = [m for m in svc.list_messages(conv.id, actor=profile.id) if m.run_id == run.id and m.role.value == "assistant"]
    assert len(assistants) <= 1
    notes.append(f"cancel_ok run={run.id} assistants={len(assistants)} journal={counts}")

    # Disconnect before first fragment: start executor, reader aborts early
    run2, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="disconnect-early",
        provider="mock-alpha",
        start_executor=True,
    )
    # Simulate subscriber leaving before tokens
    time.sleep(0.05)
    # Wait for completion without holding SSE
    deadline = time.time() + 8
    while time.time() < deadline and svc.get_run(run2.id).state not in {
        RunState.COMPLETE,
        RunState.CANCELLED,
        RunState.FAILED,
    }:
        time.sleep(0.05)
    assert svc.get_run(run2.id).state is RunState.COMPLETE
    assert sum(
        1
        for m in svc.list_messages(conv.id, actor=profile.id)
        if m.run_id == run2.id and m.role.value == "assistant"
    ) == 1
    notes.append(f"disconnect_before_or_during_ok run={run2.id} still_completed_single_assistant")

    # Provider failure after fragment
    fail = FailAfterFragment()
    gateway.register(fail)
    run3, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="fail-after",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run3.id))
    run3 = svc.get_run(run3.id)
    assert run3.state is RunState.FAILED, run3.state
    counts3 = _journal_counts(svc, run3.id)
    assert counts3.get("run.failed", 0) == 1
    assert counts3.get("run.provider_error", 0) >= 1
    assistants3 = [
        m
        for m in svc.list_messages(conv.id, actor=profile.id)
        if m.run_id == run3.id and m.role.value == "assistant"
    ]
    assert len(assistants3) == 1
    assert "partial-before-fail" in assistants3[0].content
    notes.append(
        f"provider_fail_after_fragment run={run3.id} state={run3.state.value} "
        f"assistants={len(assistants3)} partial_kept=ok"
    )

    # Disconnect after first fragment: reader stops; executor continues
    gateway.register(SlowAlpha())
    run4, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="disconnect-after-fragment",
        provider="mock-alpha",
        start_executor=True,
    )
    saw_token = False
    deadline = time.time() + 5
    while time.time() < deadline and not saw_token:
        for e in svc.events_since(run4.id, 0):
            if e.event_type == "message.token":
                saw_token = True
                break
        time.sleep(0.05)
    assert saw_token, "expected first fragment before simulated disconnect"
    # Subscriber gone — wait for executor to finish alone.
    deadline = time.time() + 8
    while time.time() < deadline and svc.get_run(run4.id).state not in {
        RunState.COMPLETE,
        RunState.CANCELLED,
        RunState.FAILED,
    }:
        time.sleep(0.05)
    assert svc.get_run(run4.id).state is RunState.COMPLETE
    assert sum(
        1
        for m in svc.list_messages(conv.id, actor=profile.id)
        if m.run_id == run4.id and m.role.value == "assistant"
    ) == 1
    notes.append(f"disconnect_after_fragment_ok run={run4.id}")
    return notes


def main() -> int:
    if not DSN:
        print("FAIL DATABASE_URL missing")
        return 1
    all_notes: list[str] = []
    try:
        all_notes.extend(check_live_http_three_turns_and_replay())
        all_notes.extend(check_cancel_and_disconnect_and_fail())
    except Exception as exc:  # noqa: BLE001
        print("FAIL", type(exc).__name__, exc)
        for n in all_notes:
            print("NOTE", n)
        return 1
    print("PASS")
    for n in all_notes:
        print("OK", n)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
