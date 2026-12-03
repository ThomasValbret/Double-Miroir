"""Partie I étape 3 — admission / idempotence (empreinte, verbatim, conflit sources)."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http import create_app
from double_miroir.adapters.persistence.attachment_store import InMemoryAttachmentStore
from double_miroir.adapters.persistence.corpus_store import InMemoryCorpusStore
from double_miroir.adapters.persistence.project_source_store import InMemoryProjectSourceStore
from double_miroir.app.attachments import AttachmentService
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.corpus import CorpusService
from double_miroir.app.projects import ProjectSourcesService
from double_miroir.domain.errors import DomainError


def _svc(tmp_path: Path) -> ConversationService:
    att = AttachmentService(store=InMemoryAttachmentStore(), root=tmp_path / "att")
    return ConversationService(
        attachments=att,
        corpus=CorpusService(attachments=att, store=InMemoryCorpusStore()),
        project_sources=ProjectSourcesService(store=InMemoryProjectSourceStore()),
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        ),
    )


def _add_source(svc: ConversationService, *, actor, project_id, text: str, label: str):
    rec = svc.attachments.upload(
        actor=actor,
        profile_id=actor,
        filename=f"{label}.txt",
        content=text.encode(),
        project_id=project_id,
    )
    src = svc.project_sources.add(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        kind="attachment",
        label=label,
        ref_id=str(rec.id),
        metadata={"digest": rec.content_hash},
    )
    svc.corpus.ingest_attachments(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        attachment_ids=[rec.id],
    )
    return rec, src


def test_parallel_identical_posts_same_receipt(tmp_path: Path):
    svc = _svc(tmp_path)
    profile, _ = svc.bootstrap_profile(email="par@ex.com", display_name="P")
    conv = svc.create_conversation(profile_id=profile.id)
    key = "parallel-idem-1"
    results: list[tuple] = []
    errors: list[BaseException] = []

    def _once() -> None:
        try:
            results.append(
                svc.send_message(
                    conversation_id=conv.id,
                    actor=profile.id,
                    content="ping parallèle",
                    provider="mock-alpha",
                    idempotency_key=key,
                    start_executor=False,
                )
            )
        except BaseException as exc:  # noqa: BLE001 — collect for assertion
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_once) for _ in range(2)]
        for f in futs:
            f.result()
    assert errors == []
    assert len(results) == 2
    assert results[0][0].id == results[1][0].id
    assert results[0][1].id == results[1][1].id
    msgs = svc.list_messages(conv.id, actor=profile.id)
    assert len([m for m in msgs if m.role.value == "user"]) == 1


def test_same_key_different_source_conflicts(tmp_path: Path):
    svc = _svc(tmp_path)
    profile, _ = svc.bootstrap_profile(email="src@ex.com", display_name="S")
    project = svc.create_project(owner_profile_id=profile.id, name="Lab")
    _, src_a = _add_source(
        svc, actor=profile.id, project_id=project.id, text="source A", label="a"
    )
    _, src_b = _add_source(
        svc, actor=profile.id, project_id=project.id, text="source B", label="b"
    )
    conv = svc.create_conversation(profile_id=profile.id, project_id=project.id)
    key = "src-conflict-1"
    run1, msg1 = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="même texte",
        provider="mock-alpha",
        source_ids=[str(src_a.id)],
        idempotency_key=key,
        start_executor=False,
    )
    with pytest.raises(DomainError, match="idempotency"):
        svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content="même texte",
            provider="mock-alpha",
            source_ids=[str(src_b.id)],
            idempotency_key=key,
            start_executor=False,
        )
    # Pas de mutation du premier reçu.
    run_again, msg_again = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="même texte",
        provider="mock-alpha",
        source_ids=[str(src_a.id)],
        idempotency_key=key,
        start_executor=False,
    )
    assert run_again.id == run1.id
    assert msg_again.id == msg1.id
    assert len(svc.list_messages(conv.id, actor=profile.id)) == 1


def test_attachment_keeps_user_text_verbatim_http(tmp_path: Path):
    """Témoin : 39 car. saisis ne deviennent pas 258 via _format_attachment_composer."""
    os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
    svc = _svc(tmp_path)
    app = create_app(svc)
    client = TestClient(app)
    auth = client.post(
        "/auth/register",
        json={
            "email": "verb@ex.com",
            "display_name": "V",
            "password": "test-password-123",
        },
    ).json()
    headers = {"Authorization": f"Bearer {auth['token']}"}
    project = client.post("/projects", json={"name": "p"}, headers=headers).json()
    conv = client.post(
        "/conversations",
        json={"project_id": project["id"], "title": "t"},
        headers=headers,
    ).json()
    up = client.post(
        "/attachments",
        headers=headers,
        files={"file": ("note.txt", b"corps piece joint pour contexte", "text/plain")},
    )
    assert up.status_code == 201, up.text
    att_id = (up.json().get("attachment") or up.json())["id"]
    typed = "question courte sur cette piece jointe!"  # 39 chars
    assert len(typed) == 39
    created = client.post(
        f"/conversations/{conv['id']}/messages",
        json={
            "content": typed,
            "provider": "mock-alpha",
            "attachment_ids": [att_id],
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    user_msg = body["user_message"]
    assert user_msg["content"] == typed
    assert len(user_msg["content"]) == 39
    assert "PIÈCES JOINTES" not in user_msg["content"]
    assert "attachments" in body
    working = svc.orchestrator.working_memory(UUID(body["run"]["id"]))
    assert working["raw_user_message"] == typed
    assert working.get("attachment_ids") == [att_id]


def test_turns_replay_without_conversation_id_no_double_thread(tmp_path: Path):
    svc = _svc(tmp_path)
    profile, account_id = svc.bootstrap_profile(email="turn@ex.com", display_name="T")
    _rec, _secret = svc.api_tokens.create(
        account_id=account_id,
        profile_id=profile.id,
        name="script",
        scopes={"providers": ["mock-alpha"]},
    )
    token = svc.api_tokens.resolve(_secret)
    out1 = svc.turns.create_turn(
        actor=profile.id,
        content="hello turn",
        provider="mock-alpha",
        idempotency_key="turn-replay-1",
        api_token=token,
    )
    out2 = svc.turns.create_turn(
        actor=profile.id,
        content="hello turn",
        provider="mock-alpha",
        idempotency_key="turn-replay-1",
        api_token=token,
    )
    assert out1["turn_id"] == out2["turn_id"]
    assert out1["conversation_id"] == out2["conversation_id"]
    # Un seul fil créé pour la clé.
    threads = [
        c
        for c in svc.workspace.list_conversations(actor=profile.id)
        if c.title == "API turn"
    ]
    assert len(threads) == 1


def test_turns_same_key_source_change_conflicts(tmp_path: Path):
    svc = _svc(tmp_path)
    profile, account_id = svc.bootstrap_profile(email="t2@ex.com", display_name="T2")
    project = svc.create_project(owner_profile_id=profile.id, name="P")
    _, src_a = _add_source(
        svc, actor=profile.id, project_id=project.id, text="A", label="sa"
    )
    _, src_b = _add_source(
        svc, actor=profile.id, project_id=project.id, text="B", label="sb"
    )
    _rec, _secret = svc.api_tokens.create(
        account_id=account_id,
        profile_id=profile.id,
        name="script",
        scopes={"providers": ["mock-alpha"]},
    )
    token = svc.api_tokens.resolve(_secret)
    first = svc.turns.create_turn(
        actor=profile.id,
        content="q",
        provider="mock-alpha",
        project_id=project.id,
        source_ids=[str(src_a.id)],
        idempotency_key="turn-src-1",
        api_token=token,
    )
    with pytest.raises(DomainError, match="idempotency"):
        svc.turns.create_turn(
            actor=profile.id,
            content="q",
            provider="mock-alpha",
            project_id=project.id,
            conversation_id=UUID(first["conversation_id"]),
            source_ids=[str(src_b.id)],
            idempotency_key="turn-src-1",
            api_token=token,
        )


def test_edit_and_regenerate_honor_chosen_model(tmp_path: Path):
    svc = _svc(tmp_path)
    profile, _ = svc.bootstrap_profile(email="model@ex.com", display_name="M")
    conv = svc.create_conversation(profile_id=profile.id)
    run, user = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="base",
        provider="mock-alpha",
        model="alpha-1",
        start_executor=False,
    )
    # Simulate assistant bubble for regenerate.
    from double_miroir.domain.entities import MessageRole

    asst = svc.workspace.append_message(
        conversation_id=conv.id,
        actor=profile.id,
        role=MessageRole.ASSISTANT,
        content="réponse",
        run_id=run.id,
    )
    run = run.model_copy(update={"assistant_message_id": asst.id})
    svc.orchestrator.update_run(run)

    edited_run, edited_msg = svc.edit_and_resend(
        conversation_id=conv.id,
        actor=profile.id,
        message_id=user.id,
        content="édité",
        provider="mock-beta",
        model="beta-9",
        start_executor=False,
    )
    assert edited_run.provider == "mock-beta"
    assert edited_run.model == "beta-9"
    assert edited_msg.content == "édité"

    # Fresh turn + assistant for regenerate with chosen model.
    run2, user2 = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="autre",
        provider="mock-alpha",
        model="alpha-1",
        start_executor=False,
    )
    asst2 = svc.workspace.append_message(
        conversation_id=conv.id,
        actor=profile.id,
        role=MessageRole.ASSISTANT,
        content="réponse 2",
        run_id=run2.id,
    )
    run2 = run2.model_copy(update={"assistant_message_id": asst2.id})
    svc.orchestrator.update_run(run2)
    regen_run, _ = svc.regenerate(
        conversation_id=conv.id,
        actor=profile.id,
        assistant_message_id=asst2.id,
        provider="mock-beta",
        model="beta-regen",
        start_executor=False,
    )
    assert regen_run.provider == "mock-beta"
    assert regen_run.model == "beta-regen"


def test_bounded_api_token_and_no_actor_leak(tmp_path: Path):
    svc = _svc(tmp_path)
    a, acct_a = svc.bootstrap_profile(email="a@ex.com", display_name="A")
    b, _acct_b = svc.bootstrap_profile(email="b@ex.com", display_name="B")
    _rec, _secret = svc.api_tokens.create(
        account_id=acct_a,
        profile_id=a.id,
        name="borné",
        scopes={
            "providers": ["mock-alpha"],
            "max_ceiling": 128,
            "efforts": ["auto", "rapide"],
        },
    )
    token = svc.api_tokens.resolve(_secret)
    with pytest.raises(DomainError, match="ceiling|effort|provider"):
        svc.turns.create_turn(
            actor=a.id,
            content="trop",
            provider="mock-alpha",
            max_output_tokens=9999,
            idempotency_key="bound-1",
            api_token=token,
        )
    with pytest.raises(DomainError, match="effort"):
        svc.turns.create_turn(
            actor=a.id,
            content="effort",
            provider="mock-alpha",
            effort="approfondi",
            idempotency_key="bound-2",
            api_token=token,
        )
    # Isolation acteur : B ne lit pas le fil de A.
    conv = svc.create_conversation(profile_id=a.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=a.id,
        content="secret A",
        provider="mock-alpha",
        start_executor=False,
    )
    with pytest.raises(DomainError):
        svc.list_messages(conv.id, actor=b.id)
    with pytest.raises(DomainError):
        svc.assert_run_access(run.id, actor=b.id)


def test_unavailable_provider_leaves_no_orphan(tmp_path: Path):
    svc = _svc(tmp_path)
    profile, _ = svc.bootstrap_profile(email="orphan@ex.com", display_name="O")
    conv = svc.create_conversation(profile_id=profile.id)
    with pytest.raises(DomainError, match="unknown provider|unavailable"):
        svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content="nope",
            provider="does-not-exist",
            start_executor=False,
        )
    assert svc.list_messages(conv.id, actor=profile.id) == []


def test_fingerprint_includes_attachment_digest(tmp_path: Path):
    svc = _svc(tmp_path)
    profile, _ = svc.bootstrap_profile(email="dig@ex.com", display_name="D")
    conv = svc.create_conversation(profile_id=profile.id)
    a1 = svc.attachments.upload(
        actor=profile.id,
        profile_id=profile.id,
        filename="one.txt",
        content=b"aaa",
    )
    a2 = svc.attachments.upload(
        actor=profile.id,
        profile_id=profile.id,
        filename="two.txt",
        content=b"bbb",
    )
    key = "att-fp-1"
    svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="avec piece",
        provider="mock-alpha",
        attachment_ids=[a1.id],
        idempotency_key=key,
        start_executor=False,
    )
    with pytest.raises(DomainError, match="idempotency"):
        svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content="avec piece",
            provider="mock-alpha",
            attachment_ids=[a2.id],
            idempotency_key=key,
            start_executor=False,
        )
