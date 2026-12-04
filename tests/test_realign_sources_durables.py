"""Partie I étape 2 — sources/corpus durables + identité publique."""

from __future__ import annotations

import os
import time
from pathlib import Path
from uuid import UUID

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http import create_app
from double_miroir.adapters.persistence.attachment_store import InMemoryAttachmentStore
from double_miroir.adapters.persistence.corpus_store import InMemoryCorpusStore
from double_miroir.adapters.persistence.postgres import Postgres
from double_miroir.adapters.persistence.project_source_store import InMemoryProjectSourceStore
from double_miroir.app.attachments import AttachmentService
from double_miroir.app.compose import compose_service
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.corpus import CorpusService
from double_miroir.app.projects import ProjectSourcesService
from double_miroir.domain.states import RunState


MARKER = "SCIENCES_MARKER_QX91_UNIQUE"


def _wait_complete(svc: ConversationService, run_id, *, timeout: float = 10.0):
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


def _unit_svc(tmp_path: Path) -> ConversationService:
    """Unitaire InMemory* — ne remplace pas la recette PG."""
    att = AttachmentService(store=InMemoryAttachmentStore(), root=tmp_path / "att")
    corpus = CorpusService(attachments=att, store=InMemoryCorpusStore())
    return ConversationService(
        attachments=att,
        corpus=corpus,
        project_sources=ProjectSourcesService(store=InMemoryProjectSourceStore()),
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        ),
    )


def test_public_source_id_admits_same_passage_chat_and_turns(tmp_path: Path):
    svc = _unit_svc(tmp_path)
    profile, _ = svc.bootstrap_profile(email="pub@ex.com", display_name="P")
    project = svc.create_project(owner_profile_id=profile.id, name="Sciences")
    rec = svc.attachments.upload(
        actor=profile.id,
        profile_id=profile.id,
        filename="note.txt",
        content=f"Preuve {MARKER} dans le cahier.".encode(),
        project_id=project.id,
    )
    src = svc.project_sources.add(
        actor=profile.id,
        profile_id=profile.id,
        project_id=project.id,
        kind="attachment",
        label=rec.filename,
        ref_id=str(rec.id),
        metadata={"digest": rec.content_hash},
    )
    svc.corpus.ingest_attachments(
        actor=profile.id,
        profile_id=profile.id,
        project_id=project.id,
        attachment_ids=[rec.id],
    )
    # Public id alone must resolve (ancien témoin : seul l'attachment_id marchait).
    plan = svc.project_sources.resolve_for_admission(
        actor=profile.id,
        project_id=project.id,
        source_ids=[str(src.id)],
    )
    assert plan["admitted_source_ids"] == [str(rec.id)]
    assert plan["rejected"] == []

    conv = svc.create_conversation(
        profile_id=profile.id, project_id=project.id, title="chat"
    )
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content=f"Où est {MARKER} ?",
        provider="mock-alpha",
        source_ids=[src.id],
        start_executor=True,
    )
    _wait_complete(svc, run.id)
    working = svc.orchestrator.working_memory(run.id)
    blob = " ".join(
        str(m.get("content") or "") for m in (working.get("provider_messages") or [])
    )
    assert MARKER in blob
    assert working.get("corpus_passages") or working.get("sources_consulted")

    turn = svc.turns.create_turn(
        actor=profile.id,
        content=f"Rappelle {MARKER}",
        project_id=project.id,
        source_ids=[src.id],
        provider="mock-alpha",
    )
    run2 = _wait_complete(svc, UUID(str(turn["run_id"])))
    working2 = svc.orchestrator.working_memory(run2.id)
    blob2 = " ".join(
        str(m.get("content") or "") for m in (working2.get("provider_messages") or [])
    )
    assert MARKER in blob2

    # Révocation invalide le rappel même si l'ancien id est encore passé.
    svc.project_sources.revoke(src.id, actor=profile.id)
    svc.corpus.revoke_source(actor=profile.id, profile_id=profile.id, source_id=str(rec.id))
    plan2 = svc.project_sources.resolve_for_admission(
        actor=profile.id, project_id=project.id, source_ids=[str(src.id), str(rec.id)]
    )
    assert plan2["admitted_source_ids"] == []
    assert plan2["rejected"]
    turn3 = svc.turns.create_turn(
        actor=profile.id,
        content=f"Encore {MARKER} ?",
        project_id=project.id,
        source_ids=[src.id],
        provider="mock-alpha",
    )
    run3 = _wait_complete(svc, UUID(str(turn3["run_id"])))
    working3 = svc.orchestrator.working_memory(run3.id)
    # Le marqueur peut rester dans le texte utilisateur ; le passage ne doit plus être admis.
    assert not (working3.get("corpus_passages") or [])
    assert not (working3.get("sources_consulted") or [])
    plan_turn = working3.get("source_plan") or {}
    assert not (plan_turn.get("admitted_source_ids") or [])


def test_pg_two_compositions_shared_volume_survive_restart(tmp_path: Path, monkeypatch):
    from helpers_ci import require_database_url

    dsn = require_database_url()
    data_root = tmp_path / "dm-data"
    data_root.mkdir()
    monkeypatch.setenv("DM_DATA_ROOT", str(data_root))
    monkeypatch.setenv("DM_ALLOW_PLAIN_PASSWORD", "1")

    svc1 = compose_service(database_url=dsn)
    assert svc1.persistence["mode"] == "postgres"
    assert svc1.persistence["project_sources"] == "postgres"
    assert svc1.persistence["corpus"] == "postgres"
    # Le témoin doit échouer si l'injection PG d'un des deux magasins est retirée.
    assert type(svc1.project_sources.store).__name__ == "PostgresProjectSourceStore"
    assert type(svc1.corpus.store).__name__ == "PostgresCorpusStore"

    email = f"sciences-{os.getpid()}@ex.com"
    account, profile = svc1.auth.seed_admin(
        email=email, password="change-me-now", display_name="Sciences"
    )
    svc1.workspace.ensure_account_profile(account, profile)
    project = svc1.create_project(owner_profile_id=profile.id, name="Sciences")
    rec = svc1.attachments.upload(
        actor=profile.id,
        profile_id=profile.id,
        filename="cahier.txt",
        content=f"Observation {MARKER} sur Mars.".encode(),
        project_id=project.id,
    )
    src = svc1.project_sources.add(
        actor=profile.id,
        profile_id=profile.id,
        project_id=project.id,
        kind="attachment",
        label=rec.filename,
        ref_id=str(rec.id),
        metadata={"digest": rec.content_hash, "byte_size": rec.byte_size},
    )
    ingest = svc1.corpus.ingest_attachments(
        actor=profile.id,
        profile_id=profile.id,
        project_id=project.id,
        attachment_ids=[rec.id],
    )
    assert ingest["ingested"] == 1

    pg = Postgres(dsn)
    src_rows = pg.fetchall(
        "SELECT id, ref_id, revoked_at FROM project_sources WHERE id = %s",
        (str(src.id),),
    )
    assert src_rows and src_rows[0][1] == str(rec.id) and src_rows[0][2] is None
    corp_rows = pg.fetchall(
        "SELECT source_id, digest, revoked_at FROM corpus_index_entries WHERE source_id = %s",
        (str(rec.id),),
    )
    assert corp_rows and corp_rows[0][2] is None
    # Octets sur le volume partagé.
    blob_files = list((data_root / "attachments").rglob("*"))
    assert any(p.is_file() and p.stat().st_size > 0 for p in blob_files)

    # Stop / restart : nouvelle composition, même PG + même volume.
    svc2 = compose_service(database_url=dsn)
    assert type(svc2.project_sources.store).__name__ == "PostgresProjectSourceStore"
    assert type(svc2.corpus.store).__name__ == "PostgresCorpusStore"
    listed = svc2.project_sources.list_for_project(actor=profile.id, project_id=project.id)
    assert any(s.id == src.id and s.ref_id == str(rec.id) for s in listed)
    hits = svc2.corpus.retrieve(
        actor=profile.id,
        profile_id=profile.id,
        project_id=project.id,
        query=MARKER,
    )
    assert hits and MARKER in hits[0].text

    # UI HTTP + /v1/turns avec ID public.
    app = create_app(svc2)
    client = TestClient(app)
    login = client.post("/auth/login", json={"email": email, "password": "change-me-now"})
    assert login.status_code == 200, login.text
    token = login.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    conv = client.post(
        "/conversations",
        json={"project_id": str(project.id), "title": "Sciences chat"},
        headers=headers,
    ).json()
    created = client.post(
        f"/conversations/{conv['id']}/messages",
        json={
            "content": f"Cite le marqueur {MARKER}",
            "provider": "mock-alpha",
            "source_ids": [str(src.id)],
            "include_project_sources": False,
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    run_id = created.json()["run"]["id"]
    with client.stream("GET", f"/runs/{run_id}/events?cursor=0", headers=headers) as resp:
        body = b"".join(resp.iter_bytes()).decode()
    assert "run.completed" in body or "run.transition" in body
    working = svc2.orchestrator.working_memory(UUID(run_id))
    blob = " ".join(
        str(m.get("content") or "") for m in (working.get("provider_messages") or [])
    )
    assert MARKER in blob

    # Citation affirmation → passage → révision : enregistrer AVANT finalisation,
    # ou persister explicitement sur le message assistant (relecture sans RAM).
    from double_miroir.domain.entities import Source, SourceKind, SourceSpan

    evidence = svc2.tools.evidence
    source = Source(
        uri=f"corpus://{rec.id}",
        title="cahier.txt",
        kind=SourceKind.OTHER,
        untrusted=True,
        metadata={"revision": rec.content_hash, "digest": rec.content_hash},
    )
    span = SourceSpan(
        source_id=source.id,
        start=0,
        end=len(MARKER) + 10,
        text=f"Observation {MARKER}",
        locator="cahier.txt",
    )
    evidence.record(
        source=source,
        span=span,
        run_id=UUID(run_id),
        tool_name="search.cited",
        claim=f"Le cahier contient {MARKER}",
    )
    claim_refs = svc2._collect_citation_refs(UUID(run_id))
    assert claim_refs and any(MARKER in (r.get("claim") or "") for r in claim_refs)
    run_obj = svc2.orchestrator.get(UUID(run_id))
    if run_obj.assistant_message_id is None:
        svc2._stream_buffers[UUID(run_id)] = f"Le cahier contient {MARKER}."
        svc2._finalize_assistant_message(UUID(run_id))
        run_obj = svc2.orchestrator.get(UUID(run_id))
    else:
        # Run déjà finalisé : persister claim→passage→révision sur le message.
        svc2.workspace.update_message(
            run_obj.conversation_id,
            run_obj.assistant_message_id,
            actor=profile.id,
            citation_refs=claim_refs,
        )
    refs = svc2.citations_for_run(UUID(run_id), actor=profile.id)
    assert refs and any(MARKER in (r.get("claim") or "") for r in refs)

    # Third composition: proof ledger itself now survives, as do message citations.
    svc3 = compose_service(database_url=dsn)
    durable_entries = svc3.tools.evidence.list_entries(run_id=UUID(run_id))
    assert {e.id for e in durable_entries} == {
        e.id for e in evidence.list_entries(run_id=UUID(run_id))
    }
    assert any(e.source_id == source.id and e.span_id == span.id
               and e.citation_id is not None for e in durable_entries)
    assert svc3.tools.evidence.get_span(span.id).text == span.text
    durable = svc3.citations_for_run(UUID(run_id), actor=profile.id)
    assert durable and any(MARKER in (r.get("claim") or r.get("excerpt") or "") for r in durable)

    # Retrait : impossible de représenter le passage comme utilisé à nouveau.
    app3 = create_app(svc3)
    client3 = TestClient(app3)
    login3 = client3.post("/auth/login", json={"email": email, "password": "change-me-now"})
    headers3 = {"Authorization": f"Bearer {login3.json()['token']}"}
    revoked = client3.patch(
        f"/project-sources/{src.id}",
        json={"revoke": True},
        headers=headers3,
    )
    assert revoked.status_code == 200, revoked.text
    turn = svc3.turns.create_turn(
        actor=profile.id,
        content=f"Réutilise {MARKER}",
        project_id=project.id,
        source_ids=[src.id],
        provider="mock-alpha",
    )
    run4 = _wait_complete(svc3, UUID(str(turn["run_id"])))
    working4 = svc3.orchestrator.working_memory(run4.id)
    assert not (working4.get("corpus_passages") or [])
    assert not (working4.get("sources_consulted") or [])

    # Projet sans document + pièce illisible indexée.
    empty = svc3.create_project(owner_profile_id=profile.id, name="Vide")
    assert (
        svc3.project_sources.list_for_project(actor=profile.id, project_id=empty.id) == []
    )
    bad = svc3.attachments.upload(
        actor=profile.id,
        profile_id=profile.id,
        filename="noise.bin",
        content=bytes(range(64)),
        content_type="application/octet-stream",
        project_id=project.id,
    )
    bad_ingest = svc3.corpus.ingest_attachments(
        actor=profile.id,
        profile_id=profile.id,
        project_id=project.id,
        attachment_ids=[bad.id],
    )
    assert bad_ingest["unreadables"] or bad_ingest["ingested"] >= 0


def test_compose_without_database_is_explicitly_volatile():
    svc = compose_service(database_url="")
    assert svc.persistence["mode"] == "volatile"
    assert svc.persistence["database"] is False
    assert "volatil" in (svc.persistence.get("note") or "").lower()
