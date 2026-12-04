"""Partie III §11 — dossier local, URL révisée, Notion fixtures, phases corpus."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from double_miroir.app.connectors.local_folder import LocalFolderConnector
from double_miroir.app.connectors.project_url import ProjectUrlCaptureService
from double_miroir.app.connectors.remote import NOTION_FIXTURES, RemoteConnectorHub
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.corpus.phases import (
    CorpusPhaseRunner,
    measure_semantic_recall_witness,
    measure_vector_vs_lexical,
)
from double_miroir.sandboxd.isolation import (
    detect_isolation,
    generated_code_execution_status,
    microvm_driver_ready,
)
from double_miroir.app.corpus.service import CorpusService
from double_miroir.app.prompt.catalog import (
    CLAIM_VERIFY_V1,
    CORPUS_BATCH_V1,
    CORPUS_SELECT_V1,
    CORPUS_SYNTH_V1,
    get_template,
)
from double_miroir.domain.errors import PolicyDeniedError


def _svc(tmp_path: Path | None = None) -> ConversationService:
    roots = None
    if tmp_path is not None:
        root = tmp_path / "allowed"
        root.mkdir(parents=True, exist_ok=True)
        roots = [str(root)]
    return ConversationService(
        local_folders=LocalFolderConnector(allowed_roots=roots) if roots else None,
    )


def test_local_folder_identity_revision_cursor_revoke_index(tmp_path: Path):
    root = tmp_path / "allowed"
    root.mkdir()
    sub = root / "corp"
    sub.mkdir()
    (sub / "a.txt").write_text("ALPHA=1\n", encoding="utf-8")
    (sub / "b.txt").write_text("BETA=2\n", encoding="utf-8")
    (sub / "c.txt").write_text("GAMMA=3\n", encoding="utf-8")

    connector = LocalFolderConnector(allowed_roots=[str(root)])
    actor = uuid4()
    binding = connector.connect(
        actor=actor, profile_id=actor, root=str(sub), read_only=True, scan_batch_size=2
    )
    st = connector.status()
    assert st["sees_remote_user_fs"] is False
    assert st["browser_import"] == "poste"

    first = connector.sync_bounded(binding.id, actor=actor, cursor="0", limit=2)
    assert first.returned == 2
    assert first.truncated is True
    assert first.cursor_after == "2"
    assert all(i.get("file_id", "").startswith(f"local:{binding.id}:") for i in first.items)
    assert all(i.get("revision") for i in first.items)

    second = connector.sync_bounded(
        binding.id, actor=actor, cursor=first.cursor_after, limit=2
    )
    assert second.returned == 1
    assert second.truncated is False

    corpus = CorpusService()
    corpus.ingest_texts(
        actor=actor,
        profile_id=actor,
        project_id=None,
        items=first.items + second.items,
        source_kind="local",
    )
    assert corpus.stats(actor=actor, profile_id=actor, project_id=None)["entries"] == 3

    connector.revoke(binding.id, actor=actor)
    n = corpus.revoke_source(
        actor=actor, profile_id=actor, source_id=str(binding.id), match_prefix=True
    )
    assert n == 3
    assert corpus.stats(actor=actor, profile_id=actor, project_id=None)["entries"] == 0

    with pytest.raises(PolicyDeniedError):
        connector.connect(
            actor=actor,
            profile_id=actor,
            root=str(tmp_path / "outside"),
            read_only=True,
        )


def test_project_url_revised_source_no_silent_overwrite():
    svc = ConversationService(
        url_captures=ProjectUrlCaptureService(timeout=0.5),
    )
    profile, _ = svc.bootstrap_profile(email="u@ex.com", display_name="U")
    # Avoid live HTTP in unit path — inline captures.
    project = svc.create_project(
        owner_profile_id=profile.id,
        name="URL",
        source_url="https://example.invalid/doc",
        capture_url=False,
    )
    c1 = svc.capture_project_url(
        project_id=project.id,
        actor=profile.id,
        uri="https://example.invalid/doc",
        inline_text="VERSION_ONE proof=A\n",
    )
    c2 = svc.capture_project_url(
        project_id=project.id,
        actor=profile.id,
        uri="https://example.invalid/doc-v2",
        inline_text="VERSION_TWO proof=B\n",
    )
    assert c1.revision == 1
    assert c2.revision == 2
    assert c1.digest != c2.digest
    rows = svc.url_captures.list_for_project(actor=profile.id, project_id=project.id)
    assert len(rows) == 2
    # Prior capture still addressable and indexed.
    stats = svc.corpus.stats(
        actor=profile.id, profile_id=profile.id, project_id=project.id
    )
    assert stats["entries"] >= 2
    hits = svc.corpus.retrieve(
        actor=profile.id,
        profile_id=profile.id,
        project_id=project.id,
        query="VERSION_ONE",
        budget_chars=2000,
    )
    assert any("VERSION_ONE" in h.text for h in hits)


def test_notion_fixtures_pagination_resume_revoke(monkeypatch):
    monkeypatch.delenv("NOTION_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_DRIVE_TOKEN", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    hub = RemoteConnectorHub()
    st = hub.notion.status()
    assert st.mode == "fixtures"
    assert st.live_qualification == "open"
    assert st.available is True

    actor = uuid4()
    session = hub.open_session(
        actor=actor, profile_id=actor, provider="notion", project_id=None
    )
    assert session.mode == "fixtures"
    assert len(session.page_ids) == len(NOTION_FIXTURES)

    page1 = hub.sync_session(session.id, actor=actor, limit=1)
    assert page1["ok"] is True
    assert page1["mode"] == "fixtures"
    assert len(page1["documents"]) == 1
    assert page1["truncated"] is True
    assert page1["next_cursor"] == "1"

    page2 = hub.sync_session(session.id, actor=actor, limit=1)
    assert len(page2["documents"]) == 1
    assert page2.get("truncated") in {False, True}

    corpus = CorpusService()
    for batch in (page1, page2):
        items = [
            {
                "path": d["uri"],
                "title": d["title"],
                "text": d["text"],
                "source_id": f"remote-session:{session.id}:notion:{d['id']}",
                "metadata": d.get("metadata") or {},
            }
            for d in batch["documents"]
        ]
        corpus.ingest_texts(
            actor=actor,
            profile_id=actor,
            project_id=None,
            items=items,
            source_kind="remote",
        )

    revoked = hub.revoke_session(session.id, actor=actor)
    assert revoked.status == "revoked"
    n = corpus.revoke_source(
        actor=actor, profile_id=actor, source_id=str(session.id), match_prefix=True
    )
    assert n >= 1


def test_corpus_phases_branched_under_budget():
    assert get_template("corpus.select") is CORPUS_SELECT_V1
    assert get_template("corpus.batch") is CORPUS_BATCH_V1
    assert get_template("corpus.synthesize") is CORPUS_SYNTH_V1
    assert get_template("verify.claims") is CLAIM_VERIFY_V1

    actor = uuid4()
    corpus = CorpusService()
    corpus.ingest_texts(
        actor=actor,
        profile_id=actor,
        project_id=None,
        items=[
            {
                "path": "p.txt",
                "title": "p",
                "text": "La clé secrète est SECRET_TOKEN=42 pour la qualification.",
                "source_id": "att-1",
            }
        ],
        source_kind="attachment",
    )
    runner = CorpusPhaseRunner(corpus, llm=None)
    plan = runner.run(
        actor=actor,
        profile_id=actor,
        project_id=None,
        question="SECRET_TOKEN",
        claims=[{"id": "c1", "text": "SECRET_TOKEN=42"}],
        mode="targeted",
        budget_chars=4000,
    )
    assert [p.phase_id for p in plan.phases] == [
        "corpus.select",
        "corpus.batch",
        "corpus.synthesize",
        "verify.claims",
    ]
    assert all(p.ok for p in plan.phases)
    assert all(p.template_fingerprint for p in plan.phases)
    assert plan.skipped_llm is True
    assert plan.claim_verdicts
    assert plan.claim_verdicts[0]["verdict"] in {"supported", "partial"}
    # Host coverage counters, not model-forged.
    assert "coverage_ratio" in plan.coverage


def test_vector_not_wired_without_paraphrase_gain():
    docs = [
        ("d1", "Le chat noir dort sur le tapis rouge près de la fenêtre."),
        ("d2", "Rapport financier Q3 avec marge brute de 12,4 pourcent."),
    ]
    # Paraphrases that share few lexical tokens with d1.
    queries = [
        ("Félidé sombre qui sommeille sur moquette écarlate", "d1"),
        ("animal domestique sombre au repos sur textile", "d1"),
    ]
    report = measure_vector_vs_lexical(docs=docs, paraphrase_queries=queries)
    assert report["wire_vector"] is False
    assert "lexical" in report["reason"].lower() or "Paraphrase" in report["reason"] or "lexical" in report["reason"]


def test_semantic_witness_mixed_no_wire_on_hash_stub():
    """§11.3 — témoin mixte ; hash stub ≠ sémantique ; oubli exclus."""
    docs = [
        ("d1", "Le dossier liège contient les archives couleur bleu marine."),
        ("d2", "Banque : le solde du compte courant est de 1200 euros."),
        ("d3", "Correction : le plafond est 5000 et non 50."),
    ]
    cases = [
        {
            "kind": "paraphrase",
            "query": "où sont les archives bleues dans le classeur liège",
            "expected_id": "d1",
        },
        {
            "kind": "homonym",
            "query": "banque du fleuve et rive gauche",
            "expected_id": None,  # must not prefer financial d2 on lexical alone
        },
        {
            "kind": "off_topic",
            "query": "recette de tarte aux pommes",
            "expected_id": None,
        },
        {
            "kind": "correction",
            "query": "plafond 5000",
            "expected_id": "d3",
        },
        {
            "kind": "forget",
            "query": "archives couleur bleu marine",
            "expected_id": None,  # d1 forgotten → miss
        },
    ]
    report = measure_semantic_recall_witness(
        docs=docs, cases=cases, forgotten_ids={"d1"}, embed_fn=None
    )
    assert report["wire_vector"] is False
    assert report["semantic_label"] is False
    assert "d1" in report["forgotten_excluded"]
    assert "paraphrase" in report["kinds"]
    assert "forget" in report["kinds"]
    forget_rows = [c for c in report["cases"] if c["kind"] == "forget"]
    assert forget_rows and forget_rows[0]["lexical_ok"] is True


def test_microvm_binary_without_driver_stays_unavailable(monkeypatch, tmp_path: Path):
    fake = tmp_path / "firecracker"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("DM_MICROVM_BIN", str(fake))
    assert microvm_driver_ready() is False
    caps = detect_isolation()
    assert caps.microvm_available is False
    assert caps.backend.value == "reinforced_subprocess"
    gen = generated_code_execution_status(caps)
    assert gen["status"] == "unavailable"
    assert "driver" in gen["detail"].lower() or "detect" in gen["detail"].lower()


def test_drive_unconfigured_without_auth(monkeypatch):
    monkeypatch.delenv("GOOGLE_DRIVE_TOKEN", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    st = RemoteConnectorHub().drive.status()
    assert st.available is False
    assert st.mode == "unconfigured"
    assert st.live_qualification == "open"
