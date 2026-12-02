"""Automatic pertinence recovery — LLM only gets relevant residual."""

from __future__ import annotations

from uuid import uuid4

from double_miroir.app.research.coverage import empty_matrix, mark_covered
from double_miroir.app.research.recovery import overlap_score, recover_from_sources, tokenize
from double_miroir.app.research.deep_search import DeepResearchService
from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.domain.entities import (
    CoverageCellStatus,
    ResearchBudget,
    ResearchContradiction,
)
from double_miroir.workers.base import DurableWorkerStore


def test_compact_payload_much_smaller_than_full_dump():
    question = "ReAct orchestrator coverage checkpoints"
    sources = []
    for i in range(20):
        sources.append(
            {
                "uri": f"https://example.org/p{i}",
                "title": f"Page {i} ReAct orchestrator" if i < 5 else f"Noise {i} baking",
                "excerpt": (
                    "The ReAct orchestrator advances checkpoints and coverage matrices. "
                    + ("x" * 800)
                )
                if i < 5
                else ("banana flour oven " * 100),
                "source_id": str(uuid4()),
                "span_id": str(uuid4()),
                "provider": "web_crawl",
                "stub": False,
            }
        )
    from double_miroir.app.research.deep_search import DeepResearchResult
    from double_miroir.domain.entities import StopReason

    result = DeepResearchResult(
        job_id=uuid4(),
        question=question,
        stop_reason=StopReason.COVERAGE_MET,
        coverage=empty_matrix(question),
        sources=sources,
        backend="web_public",
    )
    import json

    compact = json.dumps(result.as_dict(compact=True), ensure_ascii=False)
    full = json.dumps(result.as_dict(compact=False), ensure_ascii=False)
    assert "fact_ledger" in compact
    assert "for_llm" in compact
    assert len(compact) < len(full)
    assert len(compact) < len(full) * 0.7


def test_tokenize_and_overlap_are_deterministic():
    q = tokenize("ReAct orchestrator durable checkpoints")
    assert "react" in q or "orchestrator" in q
    strong = overlap_score(q, "The ReAct orchestrator advances durable checkpoints")
    weak = overlap_score(q, "Cooking recipes and garden tips")
    assert strong > 0.4
    assert weak < 0.15


def test_recovery_keeps_relevant_drops_noise():
    question = "ReAct orchestrator untrusted citations checkpoints"
    matrix = empty_matrix(question)
    sources = [
        {
            "uri": "https://example.org/react",
            "title": "ReAct orchestrator notes",
            "excerpt": "The orchestrator alone advances the ReAct state machine with checkpoints.",
            "source_id": str(uuid4()),
            "span_id": str(uuid4()),
            "citation_id": str(uuid4()),
            "provider": "web_crawl",
            "stub": False,
            "retrieved_at": "2026-01-01T00:00:00+00:00",
        },
        {
            "uri": "https://example.org/noise",
            "title": "Banana bread recipe",
            "excerpt": "Mix flour and bananas then bake at 180C for forty minutes.",
            "source_id": str(uuid4()),
            "span_id": str(uuid4()),
            "provider": "web_crawl",
            "stub": False,
            "retrieved_at": "2026-01-01T00:00:00+00:00",
        },
        {
            "uri": "https://example.org/maybe",
            "title": "Agent tooling sidebar",
            "excerpt": "Citations and spans appear in the tooling sidebar near checkpoints.",
            "source_id": str(uuid4()),
            "span_id": str(uuid4()),
            "citation_id": str(uuid4()),
            "provider": "web_public",
            "stub": False,
            "retrieved_at": "2026-01-01T00:00:00+00:00",
        },
    ]
    # Mark some aspects covered from the strong hit.
    matrix = mark_covered(
        matrix,
        aspect_key="aspect:overall",
        source_id=uuid4(),
        span_id=uuid4(),
        status=CoverageCellStatus.COVERED,
    )
    bundle = recover_from_sources(question, sources, coverage=matrix)
    uris = {f.uri for f in bundle.resolved}
    assert "https://example.org/react" in uris
    relevant = {r["uri"] for r in bundle.relevant_sources()}
    assert "https://example.org/react" in relevant
    # Noise below floor must not reach the LLM residual passages.
    noise_in_residual = any(
        (p.get("uri") == "https://example.org/noise")
        for item in bundle.residual
        for p in item.passages
    )
    assert not noise_in_residual
    assert "https://example.org/noise" not in relevant
    payload = bundle.for_llm()
    assert payload["for_llm"]["mode"] == "relevant_residual_only"
    assert bundle.as_dict()["stats"]["dropped_noise"] >= 1


def test_contradictions_go_to_residual_not_resolved():
    from uuid import UUID

    question = "checkpoints required before query"
    sid_a, sid_b = uuid4(), uuid4()
    span_a, span_b = uuid4(), uuid4()
    sources = [
        {
            "uri": "https://a.example/x",
            "title": "A",
            "excerpt": "Checkpoints are required before each query",
            "source_id": str(sid_a),
            "span_id": str(span_a),
        },
        {
            "uri": "https://b.example/y",
            "title": "B",
            "excerpt": "Checkpoints are not required before each query",
            "source_id": str(sid_b),
            "span_id": str(span_b),
        },
    ]
    contras = [
        ResearchContradiction(
            job_id=uuid4(),
            aspect_key="aspect:overall",
            claim_a=sources[0]["excerpt"],
            claim_b=sources[1]["excerpt"],
            source_id_a=sid_a,
            source_id_b=sid_b,
            span_id_a=span_a,
            span_id_b=span_b,
        )
    ]
    bundle = recover_from_sources(
        question, sources, coverage=empty_matrix(question), contradictions=contras
    )
    assert any(item.kind == "contradiction" for item in bundle.residual)
    assert not any(
        f.uri in {"https://a.example/x", "https://b.example/y"} for f in bundle.resolved
    )
    assert isinstance(contras[0].source_id_a, UUID)


def test_deep_research_as_dict_exposes_automatic_pertinence():
    from double_miroir.app.research.web_public import PublicWebBackend, set_public_backend

    def fetch(url: str) -> tuple[int, str, str]:
        if "duckduckgo.com/html" in url:
            return (
                200,
                "text/html",
                '<a class="result__a" href="https://example.org/react">ReAct</a>'
                '<div class="result__snippet">ReAct orchestrator checkpoints</div>',
            )
        if "example.org/react" in url:
            return (
                200,
                "text/html",
                "<html><head><title>ReAct</title></head><body>"
                "<p>ReAct orchestrator advances checkpoints and untrusted citations.</p>"
                "</body></html>",
            )
        if "robots.txt" in url:
            return 200, "text/plain", "User-agent: *\nAllow: /\n"
        if "wikipedia.org" in url:
            return 404, "", ""
        return 404, "", ""

    set_public_backend(
        PublicWebBackend(fetch_fn=fetch, allow_network=False, stub_fallback=False)
    )
    try:
        research = DeepResearchService(
            evidence=EvidenceRegister(), workers=DurableWorkerStore()
        )
        result = research.run(
            "ReAct orchestrator untrusted citations checkpoints",
            profile_id=uuid4(),
            run_id=uuid4(),
            families=["web_public"],
            budget=ResearchBudget(
                max_queries=3, max_steps=5, min_coverage=0.2, max_cost_usd=0.2
            ),
        )
        payload = result.as_dict(compact=True)
        assert payload.get("pertinence") == "automatic"
        assert payload.get("context_mode") == "compact"
        assert "for_llm" in payload
        assert payload["for_llm"]["mode"] == "relevant_residual_only"
        assert "fact_ledger" in payload
        assert "sources" not in payload
        assert "cells" not in payload
        full = result.as_dict(compact=False)
        assert full.get("context_mode") == "full"
        assert "sources" in full
        assert result.recovery is not None
        # On-demand evidence fetch keeps turns slim.
        if result.sources and result.sources[0].get("span_id"):
            ev = research.evidence_payload(
                span_id=__import__("uuid").UUID(result.sources[0]["span_id"])
            )
            assert ev.get("ok") is True
            assert ev.get("text")
    finally:
        set_public_backend(None)
