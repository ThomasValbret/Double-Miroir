"""Lot 3 — projets, connecteurs, corpus (tests légers + recette corpus)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from uuid import uuid4

import pytest

from double_miroir.app.attachments import AttachmentService
from double_miroir.app.connectors.local_folder import LocalFolderConnector
from double_miroir.app.connectors.remote import RemoteConnectorHub
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.corpus import CorpusService
from double_miroir.app.projects import ProjectSourcesService
from double_miroir.adapters.persistence.attachment_store import InMemoryAttachmentStore
from double_miroir.domain.errors import PolicyDeniedError


def _svc(**kwargs) -> ConversationService:
    store = InMemoryAttachmentStore()
    attachments = AttachmentService(store=store)
    corpus = CorpusService(attachments=attachments, max_workers=4)
    return ConversationService(
        attachments=attachments,
        corpus=corpus,
        project_sources=ProjectSourcesService(),
        local_folders=LocalFolderConnector(
            allowed_roots=[str(Path(".dm-data/local-folders").resolve())]
        ),
        remote_connectors=RemoteConnectorHub(),
        **kwargs,
    )


def test_project_rail_fields_and_url_versioning():
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email="p@ex.com", display_name="P")
    project = svc.create_project(
        owner_profile_id=profile.id,
        name="Corpus",
        instructions="Répondre avec preuves",
        memory_policy="project",
        source_url="https://example.com/doc",
    )
    assert project.memory_policy == "project"
    assert project.source_url_version == 1
    prev_instr_version = project.instructions_version
    updated = svc.update_project(
        project.id,
        actor=profile.id,
        source_url="https://example.com/doc-v2",
        instructions="v2",
    )
    assert updated.source_url_version == 2
    assert updated.instructions_version != prev_instr_version


def test_multi_upload_segments_digest_and_revoke_survives_store():
    store = InMemoryAttachmentStore()
    attachments = AttachmentService(store=store)
    actor = uuid4()
    rows = attachments.upload_many(
        actor=actor,
        profile_id=actor,
        files=[
            ("a.txt", b"alpha proof KEY=42", "text/plain"),
            ("b.txt", b"beta proof KEY=42", "text/plain"),
            ("dup.txt", b"alpha proof KEY=42", "text/plain"),
        ],
        project_id=None,
    )
    assert len(rows) == 3
    assert rows[0].content_hash == rows[2].content_hash  # doublon
    segs = attachments.list_segments(rows[0].id, actor=actor)
    assert segs and segs[0].digest
    assert segs[0].provenance.get("origin") == "upload"
    assert segs[0].rights.get("mode") == "read"

    # Restart simulation: new service, same store.
    attachments2 = AttachmentService(store=store)
    listed = attachments2.list(actor=actor, profile_id=actor)
    assert {r.filename for r in listed} >= {"a.txt", "b.txt", "dup.txt"}
    attachments2.revoke(rows[0].id, actor=actor)
    with pytest.raises(Exception):
        attachments2.get(rows[0].id, actor=actor)


def test_corpus_recipe_targeted_then_exhaustive(tmp_path: Path):
    """Dizaines de vrais fichiers : PDF texte, tableaux, doublons, illisibles, conflit, budget."""
    store = InMemoryAttachmentStore()
    attachments = AttachmentService(store=store, root=tmp_path / "att")
    corpus = CorpusService(attachments=attachments, max_workers=4)
    actor = uuid4()
    project_id = uuid4()

    files: list[tuple[str, bytes, str]] = []
    # Prefixed paths: notes/tables before mass under exhaustive path order.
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
    files.append(
        (
            "02_docs/brief.txt",
            ("Rapport PDF miroir\n" + ("filler line about coverage window\n" * 40)).encode(),
            "text/plain",
        )
    )
    files.append(("03_bin/noise.bin", bytes(range(256)) * 4, "application/octet-stream"))
    files.append(("03_bin/empty.dat", b"", "application/octet-stream"))
    for i in range(40):
        body = f"doc-{i}\n" + ("lorem ipsum corpus window overflow " * 80) + f"\ntag={i}\n"
        if i == 17:
            body += "SECRET_DISSEMINATED=alpha-9173\n"
        files.append((f"99_mass/doc-{i:02d}.txt", body.encode(), "text/plain"))

    records = attachments.upload_many(
        actor=actor,
        profile_id=actor,
        files=files,
        project_id=project_id,
    )
    assert len(records) >= 48

    ingest = corpus.ingest_attachments(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        attachment_ids=[r.id for r in records],
    )
    assert ingest["ingested"] >= 40
    assert ingest["unreadables"]  # au moins les binaires

    targeted = corpus.synthesize(
        actor=actor,
        profile_id=actor,
        project_id=project_id,
        question="Quel est le secret ALPHA du bunker nord ?",
        mode="targeted",
        budget_chars=4_000,
    )
    assert targeted.hits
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
    assert exhaustive.window_exceeded or exhaustive.total_chars >= 6_000 or exhaustive.hits
    assert exhaustive.conflicts  # KEY=10 vs KEY=99
    assert exhaustive.gaps is not None

    # Retrait / révocation
    victim = records[0]
    attachments.revoke(victim.id, actor=actor)
    n = corpus.revoke_source(actor=actor, profile_id=actor, source_id=str(victim.id))
    assert n >= 1
    stats = corpus.stats(actor=actor, profile_id=actor, project_id=project_id)
    assert stats["revoked"] >= 1


def test_local_folder_authorized_readonly(tmp_path: Path):
    root = tmp_path / "allowed"
    root.mkdir()
    (root / "readme.txt").write_text("hello from folder\nKEY=7\n", encoding="utf-8")
    (root / "bad.bin").write_bytes(b"\x00\x01\x02\xff")
    connector = LocalFolderConnector(allowed_roots=[str(root)])
    actor = uuid4()
    binding = connector.connect(
        actor=actor,
        profile_id=actor,
        root=str(root / "subdir"),
        read_only=True,
    )
    assert binding.config.read_only is True
    items = connector.read_files(binding.id, actor=actor)
    # subdir empty — write a file under authorized subdir
    sub = root / "subdir"
    (sub / "note.txt").write_text("folder proof VALUE=55\n", encoding="utf-8")
    items = connector.read_files(binding.id, actor=actor)
    assert any("VALUE=55" in (i.get("text") or "") for i in items)

    with pytest.raises(PolicyDeniedError):
        connector.connect(
            actor=actor,
            profile_id=actor,
            root=str(tmp_path / "outside"),
            read_only=True,
        )

    revoked = connector.revoke(binding.id, actor=actor)
    assert revoked.status == "revoked"


def test_remote_adapters_clear_status_without_auth(monkeypatch):
    monkeypatch.delenv("NOTION_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_DRIVE_TOKEN", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    hub = RemoteConnectorHub()
    # Sans clé : Notion reste disponible en mode fixtures (live ouvert) ; Drive non.
    assert hub.preferred_available() == "notion"
    statuses = {s["provider"]: s for s in hub.statuses()}
    assert statuses["notion"]["available"] is True
    assert statuses["notion"]["auth_present"] is False
    assert statuses["notion"]["mode"] == "fixtures"
    assert statuses["notion"]["live_qualification"] == "open"
    assert statuses["drive"]["auth_present"] is False
    assert statuses["drive"]["available"] is False
    assert statuses["drive"]["mode"] == "unconfigured"
    assert statuses["drive"]["live_qualification"] == "open"
    actor = uuid4()
    result = hub.fetch(actor=actor, profile_id=actor, provider="notion", limit=1)
    assert result["ok"] is True
    assert result["mode"] == "fixtures"
    assert result["documents"]


def test_project_sources_selection_and_composer_ids():
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email="s@ex.com", display_name="S")
    project = svc.create_project(owner_profile_id=profile.id, name="Sel")
    a = svc.attachments.upload(
        actor=profile.id,
        profile_id=profile.id,
        filename="one.txt",
        content=b"selected source body",
        project_id=project.id,
    )
    src = svc.project_sources.add(
        actor=profile.id,
        profile_id=profile.id,
        project_id=project.id,
        kind="attachment",
        label=a.filename,
        ref_id=str(a.id),
    )
    assert svc.project_sources.selected_ref_ids(
        actor=profile.id, project_id=project.id
    ) == [str(a.id)]
    svc.project_sources.set_selected(src.id, actor=profile.id, selected=False)
    assert svc.project_sources.selected_ref_ids(
        actor=profile.id, project_id=project.id
    ) == []


def test_migration_015_sql_is_idempotent_text():
    sql = Path("db/migrations/015_lot3_projects_corpus.sql").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS" in sql
    assert "CREATE TABLE IF NOT EXISTS attachment_segments" in sql
    assert "CREATE TABLE IF NOT EXISTS project_sources" in sql
    assert "CREATE TABLE IF NOT EXISTS corpus_index_entries" in sql
    # digest marker present for segments
    assert "digest" in sql


def test_attachment_hash_stability():
    content = b"stable bytes"
    digest = hashlib.sha256(content).hexdigest()
    svc = AttachmentService()
    actor = uuid4()
    rec = svc.upload(
        actor=actor,
        profile_id=actor,
        filename="x.txt",
        content=content,
    )
    assert rec.content_hash == digest
