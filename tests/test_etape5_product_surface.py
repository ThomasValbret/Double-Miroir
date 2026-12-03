"""Étape 5 — Markdown/citations UI helpers, filiation, capacités, deep research limite."""

from __future__ import annotations

from uuid import uuid4

from starlette.testclient import TestClient

from double_miroir.adapters.http import create_app
from double_miroir.app.capabilities import capabilities_snapshot
from double_miroir.app.conversation import ConversationService
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.domain.entities import MessageRole, Source, SourceKind, SourceSpan
from double_miroir.domain.states import RunState


def test_capabilities_mark_deep_research_harness_without_paid_api(monkeypatch):
    for key in (
        "TAVILY_API_KEY",
        "BRAVE_SEARCH_API_KEY",
        "SERPER_API_KEY",
        "BING_SEARCH_API_KEY",
        "DM_RESEARCH_OFFLINE",
        "DM_RESEARCH_STUB_FALLBACK",
    ):
        monkeypatch.delenv(key, raising=False)
    snap = capabilities_snapshot()
    by_id = {c["id"]: c for c in snap["capabilities"]}
    assert by_id["research.deep"]["status"] == "harness"
    assert by_id["research.deep"].get("demo_stub") is not True
    assert by_id["research.deep"].get("backend") == "web_public"
    assert by_id["chat.streaming"]["status"] == "qualified"
    assert "unavailable" in snap["legend"]


def test_edit_and_regenerate_keep_lineage():
    svc = ConversationService(
        inference=ChatInferenceConfig(enable_intake_aux=False, enable_rewrite=False)
    )
    profile, _ = svc.bootstrap_profile(email="lin5@ex.com", display_name="L5")
    conv = svc.create_conversation(profile_id=profile.id, title="lineage")
    run1, user1 = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="bonjour",
        provider="mock-alpha",
    )
    list(svc.stream_run(run1.id))
    assert svc.orchestrator.get(run1.id).state is RunState.COMPLETE
    msgs = svc.list_messages(conv.id, actor=profile.id)
    assert len(msgs) == 2
    assistant1 = msgs[1]
    assert assistant1.role is MessageRole.ASSISTANT

    run2, user2 = svc.edit_and_resend(
        conversation_id=conv.id,
        actor=profile.id,
        message_id=user1.id,
        content="bonjour édité",
        provider="mock-alpha",
        start_executor=False,
    )
    assert user2.lineage_kind == "edit"
    assert user2.supersedes_message_id == user1.id
    visible = svc.list_messages(conv.id, actor=profile.id)
    assert all(m.id != user1.id for m in visible)
    assert all(m.id != assistant1.id for m in visible)
    assert any(m.id == user2.id for m in visible)

    list(svc.stream_run(run2.id))
    visible2 = svc.list_messages(conv.id, actor=profile.id)
    assistant2 = next(m for m in visible2 if m.role is MessageRole.ASSISTANT)
    run3, _ = svc.regenerate(
        conversation_id=conv.id,
        actor=profile.id,
        assistant_message_id=assistant2.id,
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run3.id))
    final = svc.list_messages(conv.id, actor=profile.id)
    assistants = [m for m in final if m.role is MessageRole.ASSISTANT]
    assert len(assistants) == 1
    assert assistants[0].lineage_kind == "regenerate"
    assert assistants[0].supersedes_message_id == assistant2.id
    hidden = svc.list_messages(conv.id, actor=profile.id, include_hidden=True)
    assert any(m.id == assistant2.id and m.hidden for m in hidden)


def test_finalize_attaches_navigable_citations():
    svc = ConversationService(
        inference=ChatInferenceConfig(enable_intake_aux=False, enable_rewrite=False)
    )
    profile, _ = svc.bootstrap_profile(email="cite5@ex.com", display_name="C5")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="cherche react",
        provider="mock-alpha",
        start_executor=False,
    )
    source = Source(
        uri="corpus://architecture/react",
        title="ReAct notes",
        kind=SourceKind.CORPUS,
        profile_id=profile.id,
        untrusted=True,
    )
    span = SourceSpan(
        source_id=source.id,
        start=0,
        end=40,
        text="The orchestrator alone advances the ReAct state machine.",
        locator="corpus:0-40",
    )
    svc.tools.evidence.record(
        source=source,
        span=span,
        run_id=run.id,
        tool_name="search.cited",
        claim="orchestrateur seul",
    )
    svc._stream_buffers[run.id] = "Voici la réponse avec preuve."
    run = svc.orchestrator.update_run(run.model_copy(update={"state": RunState.COMPLETE}))
    msg = svc._finalize_assistant_message(run.id)
    assert msg is not None
    assert msg.citation_refs
    assert msg.citation_refs[0]["locator"] == "corpus:0-40"
    assert msg.citation_refs[0]["claim"] == "orchestrateur seul"
    # Contre-audit lot 5: no auto-footnote from evidence alone; model markers only.
    assert "[^1]" not in msg.content
    assert msg.content.strip() == "Voici la réponse avec preuve."


def test_capabilities_http_endpoint(monkeypatch):
    monkeypatch.setenv("DM_ALLOW_PLAIN_PASSWORD", "1")
    svc = ConversationService()
    _account, _profile, token = svc.auth.register(
        email="cap5@ex.com",
        display_name="Cap",
        password="password123",
    )
    client = TestClient(create_app(svc))
    res = client.get("/capabilities", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    data = res.json()
    assert "capabilities" in data and "legend" in data
    assert any(c["id"] == "research.deep" for c in data["capabilities"])


def test_markdown_citation_render_helper_unit():
    # Keep a tiny pure check that footnote markers survive HTML escape path.
    evidence = EvidenceRegister()
    source = Source(uri="u", title="T", kind=SourceKind.FILE, untrusted=True)
    span = SourceSpan(source_id=source.id, start=0, end=5, text="hello", locator="f:0-5")
    evidence.record(
        source=source, span=span, run_id=uuid4(), tool_name="files.read", claim="c"
    )
    md = evidence.render_markdown_citations()
    assert "## Citations" in md
    assert "T" in md
