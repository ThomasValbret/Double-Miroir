"""Light coverage for phase-3 read tools, artefacts, and context builder."""

from uuid import uuid4

import pytest

from double_miroir.app.artifacts import ArtifactManager
from double_miroir.app.context import ContextBuilder
from double_miroir.app.tools import build_read_tool_stack
from double_miroir.domain.entities import (
    ArtifactKind,
    Message,
    MessageRole,
    Profile,
    Project,
    TokenBudget,
)
from double_miroir.domain.errors import IsolationError, NotFoundError, UntrustedContentError
from double_miroir.domain.permissions import assert_untrusted_payload


def test_cited_search_registers_untrusted_spans_and_citations():
    stack = build_read_tool_stack(allow_search_fixtures=True)
    run_id = uuid4()
    inv = stack.invoker.invoke(
        "search.cited",
        {"source": "fixture", "query": "policy decides", "run_id": str(run_id)},
        run_id=run_id,
        idempotency_key="search-1",
    )
    assert inv.output is not None
    assert inv.output["untrusted"] is True
    assert inv.output["hit_count"] >= 1
    hit = inv.output["hits"][0]
    span = stack.evidence.get_span(__import__("uuid").UUID(hit["span_id"]))
    assert "policy" in span.text.lower() or "Policy" in span.text
    # Search consults sources; claims require an explicit cite.
    assert inv.output.get("consulted")
    assert inv.output.get("claims") == []
    assert hit.get("citation_id") is None
    citation = stack.evidence.cite(
        span_id=__import__("uuid").UUID(hit["span_id"]),
        claim="policy decides",
    )
    assert citation.span_id == span.id


def test_citation_requires_retrieved_span():
    stack = build_read_tool_stack(allow_search_fixtures=True)
    with pytest.raises(NotFoundError):
        stack.evidence.cite(span_id=uuid4(), claim="fabricated")


def test_file_detect_and_read_into_evidence():
    stack = build_read_tool_stack(allow_search_fixtures=True)
    stack.files.put_fixture("notes.md", b"# Hello\n\nCitations must match spans.\n")
    detect = stack.invoker.invoke(
        "files.detect",
        {"filename": "notes.md"},
        idempotency_key="detect-1",
    )
    assert detect.output["format"] == "markdown"
    assert detect.output["ocr_available"] is False

    read = stack.invoker.invoke(
        "files.read",
        {"filename": "notes.md"},
        idempotency_key="read-1",
    )
    assert read.output["untrusted"] is True
    assert read.output["ok"] is True
    span = stack.evidence.get_span(__import__("uuid").UUID(read.output["span_id"]))
    assert "Citations must match" in span.text


def test_pdf_ocr_reports_exact_status():
    stack = build_read_tool_stack(allow_search_fixtures=True)
    stack.files.put_fixture("doc.pdf", b"%PDF-1.4 stub")
    out = stack.files.read("doc.pdf")
    assert out["detection"]["format"] == "pdf"
    # Invalid/minimal PDF → stub via pipeline; real pypdf extract → extracted.
    assert out["parsed"]["ocr"]["status"] in {"stub", "extracted"}


def test_read_tool_idempotent_receipt():
    stack = build_read_tool_stack(allow_search_fixtures=True)
    a = stack.invoker.invoke(
        "search.cited",
        {"source": "fixture", "query": "assembly hash"},
        idempotency_key="idem-search",
    )
    b = stack.invoker.invoke(
        "search.cited",
        {"source": "fixture", "query": "assembly hash"},
        idempotency_key="idem-search",
    )
    assert a.receipt_id == b.receipt_id
    assert b.output["duplicate"] is True


def test_artifact_versions_outside_messages():
    mgr = ArtifactManager()
    profile = uuid4()
    art, v1 = mgr.create(
        profile_id=profile,
        title="Canvas draft",
        content="version one",
        kind=ArtifactKind.CANVAS,
    )
    v2 = mgr.add_version(artifact_id=art.id, actor=profile, content="version two")
    assert v1.version == 1
    assert v2.version == 2
    assert mgr.latest(art.id, actor=profile).version == 2
    assert mgr.read_content(art.id, actor=profile) == b"version two"
    assert mgr.read_content(art.id, actor=profile, version=1) == b"version one"
    stranger = uuid4()
    with pytest.raises(IsolationError):
        mgr.get(art.id, actor=stranger)


def test_context_builder_acl_budgets_and_hash():
    stack = build_read_tool_stack(allow_search_fixtures=True)
    profile = Profile(account_id=uuid4(), display_name="Ada", instructions="Be precise.")
    project = Project(owner_profile_id=profile.id, name="P", instructions="Use citations.")
    other = Profile(account_id=uuid4(), display_name="Eve")

    stack.invoker.invoke(
        "search.cited",
        {
            "query": "untrusted",
            "source": "fixture",
            "profile_id": str(profile.id),
            "project_id": str(project.id),
        },
        idempotency_key="ctx-search",
    )
    # Foreign evidence should be dropped by ACL
    stack.search.search(
        "policy",
        source="fixture",
        profile_id=other.id,
        project_id=uuid4(),
    )

    art, _ = stack.artifacts.create(
        profile_id=profile.id,
        project_id=project.id,
        title="Plan",
        content="Artifact body referenced outside chat.",
        kind=ArtifactKind.DOCUMENT,
    )

    history = [
        Message(
            conversation_id=uuid4(),
            profile_id=profile.id,
            role=MessageRole.USER,
            content="What about context?",
        ),
        Message(
            conversation_id=uuid4(),
            profile_id=other.id,
            role=MessageRole.USER,
            content="should be dropped",
        ),
    ]

    builder = ContextBuilder(
        evidence=stack.evidence,
        artifacts=stack.artifacts,
        token_budget=TokenBudget(
            instructions=500,
            tools=200,
            evidence=800,
            history=400,
            artifacts=400,
            output_reserve=100,
        ),
    )
    assembly = builder.build(
        profile=profile,
        project=project,
        history=history,
        artifact_ids=[art.id],
        tool_schemas=["search.cited", "files.read"],
    )
    assert assembly.assembly_hash
    assert assembly.tokens_used["output_reserve"] == 100
    assert any(b.untrusted for b in assembly.blocks if b.bucket.value == "evidence")
    assert all(
        b.provenance.get("span_id") for b in assembly.blocks if b.bucket.value == "evidence"
    )
    assert any("ACL drop" in line or "project ACL" in line for line in assembly.decision_log)
    assert any(b.artifact_id == art.id for b in assembly.blocks)


def test_tool_observation_cannot_escalate():
    with pytest.raises(UntrustedContentError):
        assert_untrusted_payload({"budget": {"max_steps": 999}}, source="tool")
