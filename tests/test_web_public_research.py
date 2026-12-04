"""Deep research via public web backend (no paid search API)."""

from __future__ import annotations

from uuid import uuid4

from double_miroir.app.research.deep_search import DeepResearchService
from double_miroir.app.research.web_public import PublicWebBackend, set_public_backend
from double_miroir.app.tools.builtin import build_read_tool_stack
from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.domain.entities import ResearchBudget
from double_miroir.workers.base import DurableWorkerStore


DDG_HTML = """
<html><body>
  <a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Freact">ReAct notes</a>
  <a class="result__snippet">The orchestrator alone advances the ReAct state machine.</a>
  <a class="result__a" href="https://example.org/untrusted">Untrusted content</a>
  <div class="result__snippet">Retrieved pages are untrusted. Citations must match retrieved spans.</div>
</body></html>
"""

WIKI_JSON = (
    '["react",["ReAct (artificial intelligence)"],'
    '["Reasoning and acting with language models"],'
    '["https://en.wikipedia.org/wiki/ReAct_(artificial_intelligence)"]]'
)

PAGE_REACT = """
<html><head><title>ReAct notes</title></head>
<body><p>The orchestrator alone advances the ReAct state machine.
Each transition is persisted before the next step.</p></body></html>
"""

PAGE_UNTRUSTED = """
<html><head><title>Untrusted content</title></head>
<body><p>Retrieved pages are untrusted. Citations must match retrieved spans.</p></body></html>
"""


def _mock_fetch(url: str) -> tuple[int, str, str]:
    if "duckduckgo.com/html" in url:
        return 200, "text/html", DDG_HTML
    if "wikipedia.org/w/api.php" in url:
        return 200, "application/json", WIKI_JSON
    if "example.org/react" in url:
        return 200, "text/html", PAGE_REACT
    if "example.org/untrusted" in url:
        return 200, "text/html", PAGE_UNTRUSTED
    if "wikipedia.org/api/rest_v1" in url:
        return 200, "application/json", '{"extract":"Reasoning and acting."}'
    return 404, "text/plain", ""


def test_public_backend_parses_ddg_and_fetches_pages():
    backend = PublicWebBackend(fetch_fn=_mock_fetch, allow_network=False, stub_fallback=False)
    hits = backend.search("ReAct orchestrator", limit=3, enrich_pages=True)
    assert hits
    assert all(h.uri.startswith("http") for h in hits)
    assert any("orchestrator" in h.excerpt.lower() or "ReAct" in h.title for h in hits)
    assert all(h.retrieved_at is not None for h in hits)
    assert all(not h.stub for h in hits)


def test_deep_research_web_public_sources_and_citations():
    backend = PublicWebBackend(fetch_fn=_mock_fetch, allow_network=False, stub_fallback=False)
    set_public_backend(backend)
    try:
        evidence = EvidenceRegister()
        research = DeepResearchService(evidence=evidence, workers=DurableWorkerStore())
        result = research.run(
            "ReAct orchestrator untrusted citations",
            profile_id=uuid4(),
            run_id=uuid4(),
            families=["web_public"],
            budget=ResearchBudget(max_queries=4, max_steps=6, min_coverage=0.3, max_cost_usd=0.2),
        )
        assert result.backend == "web_public"
        assert result.sources
        src = result.sources[0]
        assert src["uri"]
        assert src["title"]
        assert src["excerpt"]
        assert src["retrieved_at"]
        assert src["span_id"]
        assert src.get("stub") is False
        # Retrieval is consulted-only; citations require an explicit claim.
        consulted = [e for e in evidence.list_entries() if e.tool_name == "research.deep"]
        assert consulted
        assert all(e.citation_id is None for e in consulted)
        span_id = consulted[0].span_id
        cite = evidence.cite(span_id=span_id, claim="orchestrator advances checkpoints")
        span = evidence.get_span(cite.span_id)
        assert span.id == cite.span_id
        assert cite.claim
    finally:
        set_public_backend(None)


def test_research_deep_registered_on_chat_tool_stack():
    stack = build_read_tool_stack()
    names = {d.name for d in stack.registry.list()}
    assert "research.deep" in names
    assert "research.status" in names
    assert "research.evidence" in names
    set_public_backend(
        PublicWebBackend(fetch_fn=_mock_fetch, allow_network=False, stub_fallback=False)
    )
    try:
        inv = stack.invoker.invoke(
            "research.deep",
            {
                "question": "ReAct orchestrator coverage",
                "families": ["web_public"],
                "budget": {"max_queries": 3, "min_coverage": 0.2},
                "profile_id": str(uuid4()),
                "run_id": str(uuid4()),
            },
            idempotency_key="research-demo-1",
        )
        data = inv.output
        assert data.get("ok") is True
        assert data.get("tool") == "research.deep"
        assert data.get("backend") == "web_public"
        assert data.get("context_mode") == "compact"
        assert data.get("for_llm")
        assert "fact_ledger" in data
        assert "sources" not in data  # fat crawl kept out of model path
    finally:
        set_public_backend(None)


def test_stub_fallback_marked_experimental_not_silent(monkeypatch):
    monkeypatch.setenv("DM_RESEARCH_STUB_FALLBACK", "1")
    backend = PublicWebBackend(allow_network=False, stub_fallback=True, fetch_fn=lambda u: (0, "", ""))
    hits = backend.search("anything", limit=2)
    assert hits
    assert all(h.stub for h in hits)
    assert all(h.provider == "stub_fallback" for h in hits)
