"""Amorce Étape 5 — recherche de fils + citations Markdown (pas de deep research live)."""

from __future__ import annotations

from uuid import uuid4

from double_miroir.app.conversation import ConversationService
from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.domain.entities import MessageRole, Source, SourceKind, SourceSpan


def test_thread_search_finds_message_snippet():
    svc = ConversationService()
    profile, _ = svc.bootstrap_profile(email="search5@ex.com", display_name="S5")
    conv = svc.create_conversation(profile_id=profile.id, title="Projet Miroir")
    svc.workspace.append_message(
        conversation_id=conv.id,
        actor=profile.id,
        role=MessageRole.USER,
        content="Je préfère le mode sombre pour coder",
    )
    hits = svc.search_threads(actor=profile.id, query="mode sombre")
    assert hits
    assert hits[0]["conversation_id"] == str(conv.id)
    assert any("sombre" in m["snippet"] for m in hits[0]["matches"])


def test_markdown_citations_from_retrieved_spans_only():
    evidence = EvidenceRegister()
    source = Source(
        uri="corpus://demo",
        title="Demo source",
        kind=SourceKind.CORPUS,
        untrusted=True,
    )
    span = SourceSpan(
        source_id=source.id,
        start=0,
        end=20,
        text="La machine ReAct avance seule.",
        locator="corpus://demo:0-20",
    )
    evidence.record(
        source=source,
        span=span,
        run_id=uuid4(),
        tool_name="search.cited",
        claim="orchestrateur seul",
    )
    md = evidence.render_markdown_citations()
    assert md.startswith("## Citations")
    assert "Demo source" in md
    assert "orchestrateur seul" in md
    assert "corpus://demo:0-20" in md
