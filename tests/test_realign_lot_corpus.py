"""Partie II §6 — couverture corpus honnête, sous-lots, citations claim→passage."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from uuid import uuid4

from double_miroir.adapters.persistence.attachment_store import InMemoryAttachmentStore
from double_miroir.adapters.persistence.corpus_store import InMemoryCorpusStore
from double_miroir.app.attachments import AttachmentService
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.corpus import CorpusService
from double_miroir.app.corpus.service import (
    DOC_PENDING,
    DOC_REVOKED,
    DOC_TREATED_NO_HIT,
    DOC_TREATED_WITH_PROOF,
    DOC_UNREADABLE,
    EXHAUSTIVE_BATCH_SIZE,
)
from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.domain.entities import Source, SourceKind, SourceSpan
from double_miroir.domain.states import RunState

_ALLOWED = {
    DOC_TREATED_WITH_PROOF,
    DOC_TREATED_NO_HIT,
    DOC_UNREADABLE,
    DOC_PENDING,
    DOC_REVOKED,
}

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


def _build_60_recipe_files() -> list[tuple[str, bytes, str]]:
    """Prefixed paths so notes/tables are observed before mass under sous-lot order."""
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
    files.append(("02_docs/brief.pdf", _MINIMAL_PDF, "application/pdf"))
    files.append(("03_bin/noise.bin", bytes(range(256)) * 4, "application/octet-stream"))
    files.append(("03_bin/empty.dat", b"", "application/octet-stream"))
    # Masse courte + preuve determinante en dernier (path order).
    while len(files) < 60:
        i = len(files)
        body = f"doc-{i} coverage window note tag={i}\n"
        if i == 59:
            body += "SECRET_LAST=9173 decisive proof in last revision\n"
        files.append((f"99_mass/doc-{i:02d}.txt", body.encode(), "text/plain"))
    return files[:60]


def _assert_ledger(report) -> None:
    """Assertion inconditionnelle : 1 statut / doc, dénominateur code, jamais 100 % si pending."""
    assert report.documents_total == len(report.document_statuses)
    assert report.documents_total >= 1
    assert report.documents_processed + report.documents_pending == report.documents_total
    assert len(report.document_statuses) == report.documents_total
    for row in report.document_statuses:
        assert row.status in _ALLOWED, row.status
        assert row.source_id
        assert row.digest or row.status == DOC_REVOKED
        if row.status == DOC_PENDING:
            assert row.note, "pending must carry a motif"
        if row.status == DOC_UNREADABLE:
            assert "sans élément" not in (row.note or "").lower()
    if report.documents_pending > 0:
        assert report.document_coverage_ratio < 1.0
        assert report.partial is True
        assert report.remaining_note
        assert abs(
            report.document_coverage_ratio
            - (report.documents_processed / report.documents_total)
        ) < 1e-9
    else:
        assert report.document_coverage_ratio == 1.0
        assert report.partial is False


def test_witness_48_of_60_never_fake_100(tmp_path: Path):
    """Témoin : plafond 48 → 48/60, 12 non traités avec motif, pas 100 %."""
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
    _assert_ledger(first)
    counts = Counter(d.status for d in first.document_statuses)
    assert first.documents_total == 60
    assert first.documents_processed == 48
    assert first.documents_pending == 12
    assert first.document_coverage_ratio == 48 / 60
    assert counts[DOC_PENDING] == 12
    assert counts.get(DOC_TREATED_NO_HIT, 0) == 0  # non observés ≠ « sans preuve »
    assert first.stop_reason == "plafond_sous_lot"
    assert first.resume_cursor
    assert not any("SECRET_LAST" in h.text for h in first.hits)

    # Reprise sous-lot → preuve du dernier doc atteignable.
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
    _assert_ledger(second)
    assert second.documents_pending == 0
    assert second.document_coverage_ratio == 1.0
    assert any("SECRET_LAST" in h.text for h in second.hits)


def test_recipe_60_pdf_tables_conflict_unconditional_states(tmp_path: Path):
    attachments = AttachmentService(
        store=InMemoryAttachmentStore(), root=tmp_path / "att"
    )
    corpus = CorpusService(
        attachments=attachments,
        store=InMemoryCorpusStore(),
        max_workers=4,
        max_files_per_ingest=200,
    )
    actor = uuid4()
    project_id = uuid4()
    files = _build_60_recipe_files()
    assert len(files) == 60
    records = attachments.upload_many(
        actor=actor, profile_id=actor, files=files, project_id=project_id
    )
    assert len(records) == 60

    # Ingestion bornée + illisibles / doublons digest.
    ingest = corpus.ingest_attachments(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        attachment_ids=[r.id for r in records],
    )
    assert ingest["requested"] == 60
    assert ingest["ingested"] + len(ingest["unreadables"]) >= 50
    assert ingest["unreadables"]
    # Re-ingest same set → skip duplicates (resume-safe).
    again = corpus.ingest_attachments(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        attachment_ids=[r.id for r in records],
    )
    assert again["skipped_duplicates"] >= 1

    targeted = corpus.synthesize(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        question="Quel est le secret ALPHA du bunker nord ?",
        mode="targeted",
        budget_chars=4_000,
    )
    _assert_ledger(targeted)
    blob = " ".join(h.text for h in targeted.hits)
    assert "9173" in blob or "ALPHA" in blob.upper()
    assert targeted.documents_pending >= 1

    exhaustive = corpus.synthesize(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        question="Comparer KEY et le secret ALPHA avec couverture exhaustive",
        mode="exhaustive",
        budget_chars=24_000,
        batch_size=48,
    )
    _assert_ledger(exhaustive)
    assert exhaustive.documents_total == 60
    assert exhaustive.conflicts  # KEY=10 vs KEY=99
    # PDF généré : soit preuve extraite, soit illisible explicite — jamais « sans élément ».
    pdf_rows = [d for d in exhaustive.document_statuses if d.path.endswith(".pdf") or d.title.endswith(".pdf")]
    assert pdf_rows
    for row in pdf_rows:
        assert row.status in {DOC_TREATED_WITH_PROOF, DOC_UNREADABLE, DOC_PENDING}
        assert row.status != DOC_TREATED_NO_HIT

    # Si stop avant la fin, le dernier doc a un statut non traité clair ; sinon preuve atteignable.
    last = [d for d in exhaustive.document_statuses if d.path.endswith("doc-59.txt")]
    assert last
    if exhaustive.documents_pending > 0:
        assert last[0].status == DOC_PENDING
        assert last[0].note
        # Reprise jusqu'à couverture complète.
        cursor = exhaustive.resume_cursor
        prior = exhaustive.document_statuses
        merged = exhaustive
        guard = 0
        while merged.documents_pending > 0 and cursor and guard < 5:
            guard += 1
            merged = corpus.synthesize(
                actor=actor,
                profile_id=actor,
                project_id=project_id,
                question="Comparer KEY et le secret ALPHA avec couverture exhaustive",
                mode="exhaustive",
                budget_chars=24_000,
                batch_size=48,
                resume_cursor=cursor,
                prior_statuses=prior,
            )
            _assert_ledger(merged)
            prior = merged.document_statuses
            cursor = merged.resume_cursor
        assert merged.documents_pending == 0
        assert any("SECRET_LAST" in h.text for h in merged.hits)
    else:
        assert any("SECRET_LAST" in h.text for h in exhaustive.hits)

    # Invalidation retrait.
    victim = records[0]
    attachments.revoke(victim.id, actor=actor)
    n = corpus.revoke_source(actor=actor, profile_id=actor, source_id=str(victim.id))
    assert n >= 1
    stats = corpus.stats(actor=actor, profile_id=actor, project_id=project_id)
    assert stats["revoked"] >= 1


def test_ingest_http_bound_truncates(tmp_path: Path):
    attachments = AttachmentService(
        store=InMemoryAttachmentStore(), root=tmp_path / "att"
    )
    corpus = CorpusService(
        attachments=attachments,
        store=InMemoryCorpusStore(),
        max_workers=2,
        max_files_per_ingest=5,
    )
    actor = uuid4()
    project_id = uuid4()
    files = [(f"n/{i}.txt", f"x={i}\n".encode(), "text/plain") for i in range(12)]
    records = attachments.upload_many(
        actor=actor, profile_id=actor, files=files, project_id=project_id
    )
    result = corpus.ingest_attachments(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        attachment_ids=[r.id for r in records],
    )
    assert result["requested"] == 5
    assert result["ingested"] <= 5


def test_citations_claim_to_revision_not_auto_consulted():
    svc = ConversationService(
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        )
    )
    profile, _ = svc.bootstrap_profile(email="corp@ex.com", display_name="C")
    conv = svc.create_conversation(profile_id=profile.id, title="cite")
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="Synthèse.",
        provider="mock-alpha",
        start_executor=False,
    )
    evidence: EvidenceRegister = svc.tools.evidence
    source = Source(
        uri="corpus://x",
        title="x.txt",
        kind=SourceKind.OTHER,
        untrusted=True,
        metadata={"revision": "deadbeef", "digest": "deadbeef"},
    )
    evidence.record(
        source=source,
        span=SourceSpan(source_id=source.id, start=0, end=5, text="hello"),
        run_id=run.id,
        tool_name="corpus.admit",
        claim="",
    )
    assert svc.citations_for_run(run.id, actor=profile.id) == []

    evidence.record(
        source=source,
        span=SourceSpan(source_id=source.id, start=0, end=5, text="hello"),
        run_id=run.id,
        tool_name="search.cited",
        claim="Le passage dit hello",
    )
    refs = svc.citations_for_run(run.id, actor=profile.id)
    assert len(refs) == 1
    assert refs[0]["claim"] == "Le passage dit hello"
    assert refs[0]["revision"] == "deadbeef"

    svc._stream_buffers[run.id] = "Synthèse."
    run_done = svc.orchestrator.get(run.id).model_copy(update={"state": RunState.COMPLETE})
    svc.orchestrator.update_run(run_done)
    msg = svc._finalize_assistant_message(run.id)
    assert msg is not None
    assert "[^" not in msg.content
