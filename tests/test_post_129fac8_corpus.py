"""Étape 6 — Corpus documents nombreux (post-129fac8 Partie II).

Sélection tri-state (défaut / liste / none), admission (unknown/detached/
forbidden/stale), passages localisés, PDF extractible, couverture 48/60.
"""

from __future__ import annotations

import time
from pathlib import Path
from uuid import UUID, uuid4

from double_miroir.adapters.http.app import _optional_source_ids
from double_miroir.adapters.persistence.attachment_store import InMemoryAttachmentStore
from double_miroir.adapters.persistence.corpus_store import InMemoryCorpusStore
from double_miroir.adapters.persistence.project_source_store import InMemoryProjectSourceStore
from double_miroir.app.attachments import AttachmentService
from double_miroir.app.connectors.local_folder import LocalFolderConnector
from double_miroir.app.connectors.remote import RemoteConnectorHub
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.corpus import CorpusService
from double_miroir.app.corpus.service import EXHAUSTIVE_BATCH_SIZE
from double_miroir.app.projects import ProjectSourcesService
from double_miroir.domain.states import RunState

_MINIMAL_PDF = b"""%PDF-1.4
1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj
2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj
3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources<< /Font<< /F1 5 0 R >> >> >>endobj
4 0 obj<< /Length 68 >>stream
BT /F1 12 Tf 100 700 Td (PDF_PROOF=alpha-9173) Tj ET
endstream
endobj
5 0 obj<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>endobj
xref
0 6
0000000000 65535 f 
0000000009 00000 n 
0000000058 00000 n 
0000000115 00000 n 
0000000266 00000 n 
0000000385 00000 n 
trailer<< /Size 6 /Root 1 0 R >>
startxref
462
%%EOF
"""


def _svc(*, root: Path | None = None) -> ConversationService:
    att_store = InMemoryAttachmentStore()
    attachments = AttachmentService(store=att_store, root=root)
    corpus = CorpusService(
        attachments=attachments, store=InMemoryCorpusStore(), max_workers=4
    )
    return ConversationService(
        attachments=attachments,
        corpus=corpus,
        project_sources=ProjectSourcesService(store=InMemoryProjectSourceStore()),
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
    )


def _wait(svc: ConversationService, run_id, *, timeout: float = 8.0):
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


def test_optional_source_ids_tri_state():
    assert _optional_source_ids({}) is None
    assert _optional_source_ids({"source_ids": []}) == []
    assert _optional_source_ids({"source_ids": ["a", "b"]}) == ["a", "b"]


def test_empty_source_ids_does_not_revive_project_defaults(tmp_path: Path):
    svc = _svc(root=tmp_path / "att")
    profile, _ = svc.bootstrap_profile(email="c6@ex.com", display_name="C6")
    project = svc.create_project(owner_profile_id=profile.id, name="Corpus")
    rec = svc.attachments.upload(
        actor=profile.id,
        profile_id=profile.id,
        filename="secret.txt",
        content=b"MARKER_DEFAULT_ONLY=keep-out",
        project_id=project.id,
    )
    svc.project_sources.add(
        actor=profile.id,
        profile_id=profile.id,
        project_id=project.id,
        kind="attachment",
        label=rec.filename,
        ref_id=str(rec.id),
        selected=True,
        metadata={"digest": rec.content_hash},
    )
    svc.corpus.ingest_attachments(
        actor=profile.id,
        profile_id=profile.id,
        project_id=project.id,
        attachment_ids=[rec.id],
    )
    conv = svc.create_conversation(
        profile_id=profile.id, project_id=project.id, title="sel"
    )

    # Defaults (None) → selected project source admitted.
    run_def, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="defaults?",
        provider="mock-alpha",
        source_ids=None,
        start_executor=True,
    )
    _wait(svc, run_def.id)
    working_def = svc.orchestrator.working_memory(run_def.id)
    assert str(rec.id) in (working_def.get("source_ids") or [])
    assert working_def.get("corpus_passages") or working_def.get("sources_consulted")

    # Explicit none ([]) → no passages even with project selection.
    run_none, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="none please",
        provider="mock-alpha",
        source_ids=[],
        start_executor=True,
    )
    _wait(svc, run_none.id)
    working_none = svc.orchestrator.working_memory(run_none.id)
    assert working_none.get("source_ids") == []
    assert not (working_none.get("corpus_passages") or [])
    assert not (working_none.get("sources_consulted") or [])

    # /v1/turns empty list likewise.
    turn = svc.turns.create_turn(
        actor=profile.id,
        content="turn none",
        project_id=project.id,
        source_ids=[],
        provider="mock-alpha",
    )
    run_t = _wait(svc, UUID(str(turn["run_id"])))
    working_t = svc.orchestrator.working_memory(run_t.id)
    assert working_t.get("source_ids") == []
    assert not (working_t.get("corpus_passages") or [])


def test_admission_unknown_detached_forbidden_stale(tmp_path: Path):
    svc = _svc(root=tmp_path / "att")
    a, _ = svc.bootstrap_profile(email="a@ex.com", display_name="A")
    b, _ = svc.bootstrap_profile(email="b@ex.com", display_name="B")
    proj_a = svc.create_project(owner_profile_id=a.id, name="A")
    proj_a2 = svc.create_project(owner_profile_id=a.id, name="A2")
    proj_b = svc.create_project(owner_profile_id=b.id, name="B")
    rec = svc.attachments.upload(
        actor=a.id,
        profile_id=a.id,
        filename="owned.txt",
        content=b"owned-by-a",
        project_id=proj_a.id,
    )
    src = svc.project_sources.add(
        actor=a.id,
        profile_id=a.id,
        project_id=proj_a.id,
        kind="attachment",
        label=rec.filename,
        ref_id=str(rec.id),
        metadata={"digest": "rev-aaa"},
    )
    forbidden = svc.project_sources.add(
        actor=a.id,
        profile_id=a.id,
        project_id=proj_a.id,
        kind="attachment",
        label="denied",
        ref_id=str(uuid4()),
        metadata={"digest": "x", "rights": {"mode": "deny"}},
    )
    # Same actor, other project → detached (not IsolationError).
    other = svc.project_sources.add(
        actor=a.id,
        profile_id=a.id,
        project_id=proj_a2.id,
        kind="attachment",
        label="other-project",
        ref_id=str(uuid4()),
        metadata={"digest": "y"},
    )

    plan = svc.project_sources.resolve_for_admission(
        actor=a.id,
        project_id=proj_a.id,
        source_ids=[
            "not-a-uuid",
            str(other.id),
            str(forbidden.id),
            f"{src.id}@rev-bbb",
            str(src.id),
            str(rec.id),
        ],
    )
    by_status = {r["input_id"]: r["status"] for r in plan["resolved"]}
    assert by_status["not-a-uuid"] == "unknown"
    assert by_status[str(other.id)] == "detached"
    assert by_status[str(forbidden.id)] == "forbidden"
    assert by_status[f"{src.id}@rev-bbb"] == "stale"
    assert by_status[str(src.id)] == "ok"
    assert str(rec.id) in plan["admitted_source_ids"]
    assert str(forbidden.ref_id) not in plan["admitted_source_ids"]

    # Cross-profile lookup → forbidden (not legacy admit).
    plan_x = svc.project_sources.resolve_for_admission(
        actor=b.id,
        project_id=proj_b.id,
        source_ids=[str(src.id)],
    )
    assert plan_x["resolved"][0]["status"] == "forbidden"
    assert plan_x["admitted_source_ids"] == []


def test_localized_passages_and_real_pdf(tmp_path: Path):
    attachments = AttachmentService(
        store=InMemoryAttachmentStore(), root=tmp_path / "att"
    )
    corpus = CorpusService(
        attachments=attachments, store=InMemoryCorpusStore(), max_workers=2
    )
    actor = uuid4()
    project_id = uuid4()
    txt = attachments.upload(
        actor=actor,
        profile_id=actor,
        filename="note.txt",
        content=b"plain localized window",
        project_id=project_id,
        provenance={"relative_path": "notes/note.txt"},
    )
    pdf = attachments.upload(
        actor=actor,
        profile_id=actor,
        filename="docs/brief.pdf",
        content=_MINIMAL_PDF,
        project_id=project_id,
        content_type="application/pdf",
    )
    assert pdf.parse_result.get("structure", {}).get("stub") is not True
    assert "PDF_PROOF" in str(pdf.parse_result.get("text") or "")
    ingest = corpus.ingest_attachments(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        attachment_ids=[txt.id, pdf.id],
    )
    assert ingest["ingested"] >= 2
    passages = corpus.passages_for_sources(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        source_ids=[str(txt.id), str(pdf.id)],
        query="PDF_PROOF localized",
        budget_chars=4_000,
    )
    assert passages
    for p in passages:
        assert p.get("locator")
        assert "char_start" in p and "char_end" in p
        assert p["char_end"] >= p["char_start"]
    pdf_rows = [p for p in passages if "PDF_PROOF" in (p.get("text") or "")]
    assert pdf_rows
    assert pdf_rows[0].get("page") == 1
    assert "page=1" in str(pdf_rows[0].get("locator") or "")


def _assert_coverage_ledger(report) -> None:
    """Local copy of realign ledger asserts (CI has no ``tests`` package)."""
    from double_miroir.app.corpus.service import (
        DOC_PENDING,
        DOC_REVOKED,
        DOC_TREATED_NO_HIT,
        DOC_TREATED_WITH_PROOF,
        DOC_UNREADABLE,
    )

    allowed = {
        DOC_TREATED_WITH_PROOF,
        DOC_TREATED_NO_HIT,
        DOC_UNREADABLE,
        DOC_PENDING,
        DOC_REVOKED,
    }
    assert report.documents_total == len(report.document_statuses)
    assert report.documents_total >= 1
    assert report.documents_processed + report.documents_pending == report.documents_total
    for row in report.document_statuses:
        assert row.status in allowed, row.status
        if row.status == DOC_PENDING:
            assert row.note
    if report.documents_pending > 0:
        assert report.document_coverage_ratio < 1.0
        assert report.partial is True


def test_coverage_48_of_60_honest_and_secret_last(tmp_path: Path):
    """Re-proof: sous-lot 48/60 never fake 100%; SECRET_LAST reachable on resume."""
    attachments = AttachmentService(
        store=InMemoryAttachmentStore(), root=tmp_path / "att"
    )
    corpus = CorpusService(
        attachments=attachments, store=InMemoryCorpusStore(), max_workers=4
    )
    actor = uuid4()
    project_id = uuid4()
    files = []
    for i in range(60):
        body = f"coverage secret alpha document {i}\n" + ("filler word " * 12)
        if i == 59:
            body += "SECRET_LAST=9173 decisive proof\n"
        files.append((f"d/{i:02d}.txt", body.encode(), "text/plain"))
    records = attachments.upload_many(
        actor=actor, profile_id=actor, files=files, project_id=project_id
    )
    assert len(records) == 60
    corpus.ingest_attachments(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        attachment_ids=[r.id for r in records],
    )
    first = corpus.synthesize(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        question="coverage secret alpha",
        mode="exhaustive",
        budget_chars=200_000,
        batch_size=EXHAUSTIVE_BATCH_SIZE,
    )
    _assert_coverage_ledger(first)
    assert first.documents_total == 60
    assert first.documents_processed == EXHAUSTIVE_BATCH_SIZE
    assert first.documents_pending == 60 - EXHAUSTIVE_BATCH_SIZE
    assert first.document_coverage_ratio == EXHAUSTIVE_BATCH_SIZE / 60
    assert first.partial is True
    assert first.stop_reason == "plafond_sous_lot"
    assert not any("SECRET_LAST" in h.text for h in first.hits)

    second = corpus.synthesize(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        question="coverage secret alpha",
        mode="exhaustive",
        budget_chars=200_000,
        batch_size=EXHAUSTIVE_BATCH_SIZE,
        resume_cursor=first.resume_cursor,
        prior_statuses=first.document_statuses,
    )
    _assert_coverage_ledger(second)
    assert second.documents_pending == 0
    assert any("SECRET_LAST" in h.text for h in second.hits)
