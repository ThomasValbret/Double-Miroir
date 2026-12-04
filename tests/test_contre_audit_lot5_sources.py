"""Contre-audit lot 5 — sources durables, source_ids→passages, couverture, citations."""

from __future__ import annotations

import time
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from double_miroir.adapters.persistence.attachment_store import InMemoryAttachmentStore
from double_miroir.adapters.persistence.corpus_store import InMemoryCorpusStore
from double_miroir.adapters.persistence.project_source_store import InMemoryProjectSourceStore
from double_miroir.app.attachments import AttachmentService
from double_miroir.app.connectors.local_folder import LocalFolderConnector
from double_miroir.app.connectors.remote import RemoteConnectorHub
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.corpus import CorpusService
from double_miroir.app.projects import ProjectSourcesService
from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.domain.entities import Source, SourceKind, SourceSpan
from double_miroir.domain.states import RunState


def _svc(
    *,
    attachment_store=None,
    corpus_store=None,
    project_source_store=None,
    root: Path | None = None,
    **kwargs,
) -> ConversationService:
    att_store = attachment_store or InMemoryAttachmentStore()
    attachments = AttachmentService(store=att_store, root=root)
    c_store = corpus_store or InMemoryCorpusStore()
    corpus = CorpusService(attachments=attachments, store=c_store, max_workers=4)
    ps_store = project_source_store or InMemoryProjectSourceStore()
    return ConversationService(
        attachments=attachments,
        corpus=corpus,
        project_sources=ProjectSourcesService(store=ps_store),
        local_folders=LocalFolderConnector(
            allowed_roots=[str((root or Path(".dm-data/local-folders")).resolve())]
        ),
        remote_connectors=RemoteConnectorHub(),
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


def _build_60_files() -> list[tuple[str, bytes, str]]:
    files: list[tuple[str, bytes, str]] = []
    files.append(("00_notes/alpha.txt", b"Le secret ALPHA est 9173 dans le bunker nord.", "text/plain"))
    files.append(("00_notes/beta.txt", b"TOTAL = 42\nKEY=10\nvoir aussi tableau.", "text/plain"))
    files.append(("00_notes/gamma.txt", b"KEY=99\nConflit volontaire sur KEY.", "text/plain"))
    files.append(("00_notes/dup.txt", b"Le secret ALPHA est 9173 dans le bunker nord.", "text/plain"))
    files.append(
        (
            "01_tables/ventes.csv",
            b"region,amount\nnord,12\nsud,30\nest,0\n",
            "text/csv",
        )
    )
    files.append(
        (
            "01_tables/stock.csv",
            b"sku,qty\nA1,4\nB2,8\nC3,2\n",
            "text/csv",
        )
    )
    # Minimal PDF-like twin + text brief
    files.append(
        (
            "02_docs/brief.txt",
            ("Rapport PDF miroir\n" + ("filler line about coverage window\n" * 40)).encode(),
            "text/plain",
        )
    )
    # Real-ish PDF bytes (header) — may be unreadable without pypdf
    files.append(
        (
            "02_docs/brief.pdf",
            b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n",
            "application/pdf",
        )
    )
    files.append(("03_bin/noise.bin", bytes(range(256)) * 4, "application/octet-stream"))
    files.append(("03_bin/empty.dat", b"", "application/octet-stream"))
    # Mass to exceed window → 60 total
    while len(files) < 60:
        i = len(files)
        body = f"doc-{i}\n" + ("lorem ipsum corpus window overflow " * 80) + f"\ntag={i}\n"
        if i == 17:
            body += "SECRET_DISSEMINATED=alpha-9173\n"
        files.append((f"99_mass/doc-{i:02d}.txt", body.encode(), "text/plain"))
    return files[:60]


def test_corpus_and_sources_survive_restart(tmp_path: Path):
    att_store = InMemoryAttachmentStore()
    corpus_store = InMemoryCorpusStore()
    ps_store = InMemoryProjectSourceStore()
    svc1 = _svc(
        attachment_store=att_store,
        corpus_store=corpus_store,
        project_source_store=ps_store,
        root=tmp_path / "att1",
    )
    profile, _ = svc1.bootstrap_profile(email="r@ex.com", display_name="R")
    project = svc1.create_project(owner_profile_id=profile.id, name="Durable")
    rec = svc1.attachments.upload(
        actor=profile.id,
        profile_id=profile.id,
        filename="keep.txt",
        content=b"preuve durable MARKER=42",
        project_id=project.id,
    )
    svc1.project_sources.add(
        actor=profile.id,
        profile_id=profile.id,
        project_id=project.id,
        kind="attachment",
        label=rec.filename,
        ref_id=str(rec.id),
    )
    ingest = svc1.corpus.ingest_attachments(
        actor=profile.id,
        profile_id=profile.id,
        project_id=project.id,
        attachment_ids=[rec.id],
    )
    assert ingest["ingested"] == 1

    # Restart: new services, same stores.
    svc2 = _svc(
        attachment_store=att_store,
        corpus_store=corpus_store,
        project_source_store=ps_store,
        root=tmp_path / "att1",
    )
    listed = svc2.attachments.list(
        actor=profile.id, profile_id=profile.id, project_id=project.id
    )
    assert any(r.id == rec.id for r in listed)
    sources = svc2.project_sources.list_for_project(
        actor=profile.id, project_id=project.id
    )
    assert sources and sources[0].ref_id == str(rec.id)
    hits = svc2.corpus.retrieve(
        actor=profile.id,
        profile_id=profile.id,
        project_id=project.id,
        query="MARKER durable",
    )
    assert hits and "MARKER=42" in hits[0].text


def test_source_ids_reach_model_via_chat_and_turns(tmp_path: Path):
    att_store = InMemoryAttachmentStore()
    corpus_store = InMemoryCorpusStore()
    svc = _svc(
        attachment_store=att_store,
        corpus_store=corpus_store,
        root=tmp_path / "att",
    )
    profile, _ = svc.bootstrap_profile(email="s@ex.com", display_name="S")
    project = svc.create_project(owner_profile_id=profile.id, name="Sources")
    rec = svc.attachments.upload(
        actor=profile.id,
        profile_id=profile.id,
        filename="proof.txt",
        content=b"TOKEN_SOURCE_IDS_PASSAGE=zeta-77",
        project_id=project.id,
    )
    svc.project_sources.add(
        actor=profile.id,
        profile_id=profile.id,
        project_id=project.id,
        kind="attachment",
        label=rec.filename,
        ref_id=str(rec.id),
    )
    svc.corpus.ingest_attachments(
        actor=profile.id,
        profile_id=profile.id,
        project_id=project.id,
        attachment_ids=[rec.id],
    )
    conv = svc.create_conversation(
        profile_id=profile.id, project_id=project.id, title="chat"
    )

    # Chat path
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="Quel est le TOKEN_SOURCE_IDS_PASSAGE ?",
        provider="mock-alpha",
        source_ids=[rec.id],
        start_executor=True,
    )
    _wait_complete(svc, run.id)
    working = svc.orchestrator.working_memory(run.id)
    blob = " ".join(
        str(m.get("content") or "") for m in (working.get("provider_messages") or [])
    )
    assert "TOKEN_SOURCE_IDS_PASSAGE=zeta-77" in blob
    assert working.get("corpus_passages") or working.get("sources_consulted")

    # /v1/turns façade
    turn = svc.turns.create_turn(
        actor=profile.id,
        content="Rappelle le TOKEN_SOURCE_IDS_PASSAGE",
        project_id=project.id,
        source_ids=[rec.id],
        provider="mock-alpha",
    )
    run2 = _wait_complete(svc, UUID(str(turn["run_id"])))
    working2 = svc.orchestrator.working_memory(run2.id)
    blob2 = " ".join(
        str(m.get("content") or "") for m in (working2.get("provider_messages") or [])
    )
    assert "TOKEN_SOURCE_IDS_PASSAGE=zeta-77" in blob2
    assert str(rec.id) in (working2.get("source_ids") or [])


def test_recipe_60_files_document_coverage_not_fake_100(tmp_path: Path):
    att_store = InMemoryAttachmentStore()
    corpus_store = InMemoryCorpusStore()
    attachments = AttachmentService(store=att_store, root=tmp_path / "att")
    corpus = CorpusService(attachments=attachments, store=corpus_store, max_workers=4)
    actor = uuid4()
    project_id = uuid4()
    files = _build_60_files()
    assert len(files) == 60
    records = attachments.upload_many(
        actor=actor, profile_id=actor, files=files, project_id=project_id
    )
    assert len(records) == 60
    ingest = corpus.ingest_attachments(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        attachment_ids=[r.id for r in records],
    )
    assert ingest["ingested"] + len(ingest["unreadables"]) >= 50
    assert ingest["unreadables"]

    targeted = corpus.synthesize(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        question="Quel est le secret ALPHA du bunker nord ?",
        mode="targeted",
        budget_chars=4_000,
    )
    blob = " ".join(h.text for h in targeted.hits)
    assert "9173" in blob or "ALPHA" in blob.upper()

    exhaustive = corpus.synthesize(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        question="Comparer KEY et le secret ALPHA avec couverture exhaustive",
        mode="exhaustive",
        budget_chars=6_000,
    )
    assert exhaustive.documents_total == 60
    assert len(exhaustive.document_statuses) == 60
    assert exhaustive.conflicts  # KEY=10 vs KEY=99
    # Unconditional ledger: pending ⇒ never 100 %; every row has a status+motif.
    assert (
        exhaustive.documents_processed + exhaustive.documents_pending
        == exhaustive.documents_total
    )
    for row in exhaustive.document_statuses:
        assert row.status
        if row.status == "en attente/non traité":
            assert row.note
    if exhaustive.documents_pending > 0:
        assert exhaustive.document_coverage_ratio < 1.0
        assert exhaustive.partial is True
        assert exhaustive.remaining_note
    else:
        assert exhaustive.document_coverage_ratio == 1.0
    # Aspect coverage is separate and must not be confused with document ratio.
    assert "document_coverage_ratio" in exhaustive.to_dict()
    assert exhaustive.coverage_ratio != exhaustive.document_coverage_ratio or (
        exhaustive.documents_pending == 0
    )

    # Revocation invalidates index row.
    victim = records[0]
    attachments.revoke(victim.id, actor=actor)
    n = corpus.revoke_source(actor=actor, profile_id=actor, source_id=str(victim.id))
    assert n >= 1
    stats = corpus.stats(actor=actor, profile_id=actor, project_id=project_id)
    assert stats["revoked"] >= 1


def test_citations_require_claim_no_auto_footnotes():
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email="c@ex.com", display_name="C")
    conv = svc.create_conversation(profile_id=profile.id, title="cite")
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="Synthèse.",
        provider="mock-alpha",
        start_executor=False,
    )
    # Simulate consulted evidence without claim (former footnote bug).
    evidence: EvidenceRegister = svc.tools.evidence
    source = Source(
        uri="corpus://x",
        title="x.txt",
        kind=SourceKind.OTHER,
        untrusted=True,
    )
    span = SourceSpan(source_id=source.id, start=0, end=5, text="hello")
    evidence.record(source=source, span=span, run_id=run.id, tool_name="corpus.admit", claim="")
    refs = svc.citations_for_run(run.id, actor=profile.id)
    assert refs == []

    # Claim-bearing citation is kept.
    evidence.record(
        source=source,
        span=SourceSpan(source_id=source.id, start=0, end=5, text="hello"),
        run_id=run.id,
        tool_name="search.cited",
        claim="Le passage dit hello",
    )
    refs2 = svc.citations_for_run(run.id, actor=profile.id)
    assert len(refs2) == 1
    assert refs2[0]["claim"] == "Le passage dit hello"

    # Finalize must not invent [^1] when the model wrote none.
    svc._stream_buffers[run.id] = "Synthèse."
    run_done = svc.orchestrator.get(run.id).model_copy(update={"state": RunState.COMPLETE})
    svc.orchestrator.update_run(run_done)
    msg = svc._finalize_assistant_message(run.id)
    assert msg is not None
    assert msg.content.strip() == "Synthèse."
    assert "[^" not in msg.content
    # Claim-bearing refs still persist on the message for the activity panel.
    assert any(r.get("claim") for r in (msg.citation_refs or []))


def test_local_folder_and_remote_status(tmp_path: Path, monkeypatch):
    root = tmp_path / "allowed"
    root.mkdir()
    (root / "note.txt").write_text("folder VALUE=55\n", encoding="utf-8")
    connector = LocalFolderConnector(allowed_roots=[str(root)])
    actor = uuid4()
    binding = connector.connect(
        actor=actor, profile_id=actor, root=str(root), read_only=True
    )
    items = connector.read_files(binding.id, actor=actor)
    assert any("VALUE=55" in (i.get("text") or "") for i in items)

    monkeypatch.delenv("NOTION_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_DRIVE_TOKEN", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    hub = RemoteConnectorHub()
    statuses = {s["provider"]: s for s in hub.statuses()}
    assert statuses["notion"]["mode"] == "fixtures"
    assert statuses["notion"]["live_qualification"] == "open"
    assert statuses["drive"]["auth_present"] is False
    assert statuses["drive"]["mode"] == "unconfigured"
    result = hub.fetch(actor=actor, profile_id=actor, provider="notion", limit=1)
    assert result["ok"] is True
    assert result["mode"] == "fixtures"
    assert result["documents"]
