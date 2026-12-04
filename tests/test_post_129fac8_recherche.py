"""Étape 5 — Recherche et citations (post-129fac8 Partie II).

Recettes : Web simple, deep bouton/naturel/API, projet+hors, page répétée,
contradictions, citation claim-only, moteur down, zéro résultat, reprise job.
"""

from __future__ import annotations

from uuid import uuid4

from double_miroir.app.conversation.intake import IntentRoute, _heuristic_intent
from double_miroir.app.research.deep_search import DeepResearchService
from double_miroir.app.research.outcomes import ResearchOutcome, classify_research_outcome
from double_miroir.app.research.web_public import PublicWebBackend, set_public_backend
from double_miroir.app.tools.builtin import build_read_tool_stack
from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.app.tools.wire import inject_host_identity, normalize_tool_arguments
from double_miroir.domain.entities import ResearchBudget, StopReason, WorkerStatus
from double_miroir.workers.base import DurableWorkerStore


DDG_HTML = """
<html><body>
  <a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Freact">ReAct notes</a>
  <a class="result__snippet">The orchestrator alone advances the ReAct state machine.</a>
  <a class="result__a" href="https://example.org/react">ReAct notes dup</a>
  <div class="result__snippet">The orchestrator alone advances the ReAct state machine.</div>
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
<body><p>Retrieved pages are untrusted. Citations must match retrieved spans.
Checkpoints are required before each query.</p></body></html>
"""

PAGE_CONTRA = """
<html><head><title>Contradiction page</title></head>
<body><p>Checkpoints are not required before each query. Skip durable workers.</p></body></html>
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
    if "example.org/contra" in url:
        return 200, "text/html", PAGE_CONTRA
    if "wikipedia.org/api/rest_v1" in url:
        return 200, "application/json", '{"extract":"Reasoning and acting."}'
    return 404, "text/plain", ""


def _mock_down(url: str) -> tuple[int, str, str]:
    return 0, "", ""


def _mock_empty_serp(url: str) -> tuple[int, str, str]:
    if "duckduckgo.com/html" in url:
        return 200, "text/html", "<html><body>no results</body></html>"
    if "wikipedia.org/w/api.php" in url:
        return 200, "application/json", '["q",[], [], []]'
    return 404, "text/plain", ""


def test_web_simple_cited_search_uses_limited_public_engine():
    set_public_backend(
        PublicWebBackend(fetch_fn=_mock_fetch, allow_network=False, stub_fallback=False)
    )
    try:
        stack = build_read_tool_stack()
        out = stack.search.search(
            "ReAct orchestrator",
            run_id=uuid4(),
            source="web_public",
            limit=3,
        )
        assert out["backend"] == "web_public"
        assert out["hit_count"] >= 1
        assert out["outcome"] == ResearchOutcome.TERMINE.value
        assert out["claims"] == []
        assert all(h.get("citation_id") is None for h in out["hits"])
        assert all(h["uri"].startswith("http") for h in out["hits"])
    finally:
        set_public_backend(None)


def test_deep_activation_button_natural_api():
    # Bouton / exhaustive → autorun deep
    button = IntentRoute(recherche_web=True, corpus_mode="exhaustive", reason="ui_deep_button")
    assert "research.deep" in button.tool_names()
    assert "search.cited" not in button.tool_names()
    assert "search.cited" in button.announced_tool_names()

    # Naturel
    natural = _heuristic_intent("Fais une recherche approfondie sur ReAct")
    assert natural.recherche_web is True
    assert "research.deep" in natural.tool_names()
    assert natural.corpus_mode == "exhaustive"

    # Simple « cherche » → cited only
    simple = _heuristic_intent("cherche des sources sur ReAct")
    assert simple.tool_names() == ["search.cited"]
    assert "research.deep" in simple.announced_tool_names()

    # API direct
    stack = build_read_tool_stack()
    set_public_backend(
        PublicWebBackend(fetch_fn=_mock_fetch, allow_network=False, stub_fallback=False)
    )
    try:
        inv = stack.invoker.invoke(
            "research.deep",
            {
                "question": "ReAct orchestrator",
                "families": ["web_public"],
                "budget": {"max_queries": 2, "min_coverage": 0.2},
                "profile_id": str(uuid4()),
            },
            idempotency_key="deep-api-1",
        )
        assert inv.output["ok"] is True
        assert inv.output["tool"] == "research.deep"
        assert inv.output["backend"] == "web_public"
        assert inv.output["outcome"] in {
            ResearchOutcome.TERMINE.value,
            ResearchOutcome.PARTIELLE.value,
            ResearchOutcome.BUDGET.value,
        }
    finally:
        set_public_backend(None)


def test_research_deep_schema_with_and_without_project():
    stack = build_read_tool_stack()
    schema = stack.registry.get("research.deep").input_schema
    # Avec projet
    with_proj = normalize_tool_arguments(
        "research.deep",
        {"query": "Mars climate"},
    )
    with_proj = inject_host_identity(
        with_proj,
        run_id=uuid4(),
        profile_id=uuid4(),
        project_id=uuid4(),
    )
    assert "question" in with_proj
    assert "project_id" in with_proj
    # Hors projet — clé absente, jamais null
    hors = inject_host_identity(
        normalize_tool_arguments("research.deep", {"query": "Mars"}),
        run_id=uuid4(),
        profile_id=uuid4(),
        project_id=None,
    )
    assert "project_id" not in hors
    assert hors.get("project_id", "MISSING") == "MISSING"
    assert "question" in schema.get("required", [])


def test_project_and_hors_scope_on_sources():
    set_public_backend(
        PublicWebBackend(fetch_fn=_mock_fetch, allow_network=False, stub_fallback=False)
    )
    try:
        research = DeepResearchService(
            evidence=EvidenceRegister(), workers=DurableWorkerStore()
        )
        project_id = uuid4()
        in_proj = research.run(
            "ReAct orchestrator",
            profile_id=uuid4(),
            project_id=project_id,
            families=["web_public"],
            budget=ResearchBudget(max_queries=2, min_coverage=0.2, max_cost_usd=0.2),
        )
        assert in_proj.project_id == project_id
        assert in_proj.as_dict()["project_scoped"] is True
        assert any(s.get("project_id") == str(project_id) for s in in_proj.sources)

        hors = research.run(
            "ReAct orchestrator untrusted",
            profile_id=uuid4(),
            project_id=None,
            families=["web_public"],
            budget=ResearchBudget(max_queries=2, min_coverage=0.2, max_cost_usd=0.2),
        )
        assert hors.project_id is None
        assert hors.as_dict()["project_scoped"] is False
        assert all(s.get("project_id") in {None, ""} for s in hors.sources)
    finally:
        set_public_backend(None)


def test_repeated_page_deduped_once_per_job():
    set_public_backend(
        PublicWebBackend(fetch_fn=_mock_fetch, allow_network=False, stub_fallback=False)
    )
    try:
        research = DeepResearchService(
            evidence=EvidenceRegister(), workers=DurableWorkerStore()
        )
        result = research.run(
            "ReAct",
            profile_id=uuid4(),
            families=["web_public"],
            budget=ResearchBudget(max_queries=4, min_coverage=0.1, max_cost_usd=0.2),
        )
        uris = [s["uri"].rstrip("/") for s in result.sources]
        assert len(uris) == len(set(uris))
        assert result.checkpoints >= 1
        job = research.workers.get(result.job_id)
        assert "seen_uris" in (job.working_memory or {})
    finally:
        set_public_backend(None)


def test_contradictions_detected_across_sources(monkeypatch):
    from double_miroir.domain.entities import Source, SourceKind, SourceSpan

    def _conflicting_family(family, query, **kwargs):
        a = Source(
            uri="https://example.org/pro-checkpoints",
            title="Pro",
            kind=SourceKind.WEB,
            profile_id=kwargs.get("profile_id"),
            project_id=kwargs.get("project_id"),
            untrusted=True,
            metadata={"family": family, "provider": "fixture", "stub": False},
        )
        b = Source(
            uri="https://example.org/anti-checkpoints",
            title="Anti",
            kind=SourceKind.WEB,
            profile_id=kwargs.get("profile_id"),
            project_id=kwargs.get("project_id"),
            untrusted=True,
            metadata={"family": family, "provider": "fixture", "stub": False},
        )
        sa = SourceSpan(
            source_id=a.id,
            start=0,
            end=48,
            text="Checkpoints are required before each query",
            locator="pro",
        )
        sb = SourceSpan(
            source_id=b.id,
            start=0,
            end=52,
            text="Checkpoints are not required before each query",
            locator="anti",
        )
        return [(a, sa), (b, sb)]

    monkeypatch.setattr(
        "double_miroir.app.research.deep_search.search_family",
        _conflicting_family,
    )
    research = DeepResearchService(
        evidence=EvidenceRegister(), workers=DurableWorkerStore()
    )
    result = research.run(
        "Checkpoints are required before each query",
        profile_id=uuid4(),
        families=["web_public"],
        budget=ResearchBudget(max_queries=2, min_coverage=0.2, max_cost_usd=0.2),
    )
    assert result.sources
    assert result.contradictions
    assert any(
        c.status.value == "contradicted" for c in result.coverage.cells
    ) or result.contradictions


def test_citation_only_on_supported_affirmation():
    set_public_backend(
        PublicWebBackend(fetch_fn=_mock_fetch, allow_network=False, stub_fallback=False)
    )
    try:
        stack = build_read_tool_stack()
        out = stack.search.search("ReAct orchestrator", source="web_public")
        assert out["claims"] == []
        span_id = __import__("uuid").UUID(out["hits"][0]["span_id"])
        cite = stack.evidence.cite(
            span_id=span_id, claim="The orchestrator advances the ReAct state machine"
        )
        assert cite.claim
        # Deep path also consulted-only
        deep = stack.research.run(
            "ReAct orchestrator",
            families=["web_public"],
            budget=ResearchBudget(max_queries=2, min_coverage=0.2),
        )
        entries = [
            e for e in stack.evidence.list_entries() if e.tool_name == "research.deep"
        ]
        assert entries
        assert all(e.citation_id is None for e in entries)
        assert deep.as_dict().get("claims") == []
    finally:
        set_public_backend(None)


def test_engine_down_and_zero_results_distinguished():
    # Engine down
    set_public_backend(
        PublicWebBackend(fetch_fn=_mock_down, allow_network=False, stub_fallback=False)
    )
    try:
        stack = build_read_tool_stack()
        down = stack.search.search(
            "zzzxuniquequerynomatch",
            source="web_public",
        )
        assert down["outcome"] == ResearchOutcome.AUCUNE_SOURCE.value
        assert down["detail"] == "engine_down"
        assert down["hit_count"] == 0
    finally:
        set_public_backend(None)

    # Zero results (engine answers empty SERP)
    set_public_backend(
        PublicWebBackend(fetch_fn=_mock_empty_serp, allow_network=False, stub_fallback=False)
    )
    try:
        stack = build_read_tool_stack()
        empty = stack.search.search("zzzxuniquequerynomatch", source="web_public")
        assert empty["outcome"] == ResearchOutcome.AUCUNE_SOURCE.value
        assert empty["detail"] == "zero_results"
        assert empty["hit_count"] == 0
    finally:
        set_public_backend(None)


def test_budget_cancel_complete_outcomes_and_job_resume(monkeypatch):
    research = DeepResearchService(
        evidence=EvidenceRegister(), workers=DurableWorkerStore()
    )
    question = "zxqwv uniqueaspectalpha uniqueaspectbeta raretopicomega"
    first = research.run(
        question,
        profile_id=uuid4(),
        families=["corpus", "web"],
        budget=ResearchBudget(
            max_queries=2, max_steps=4, max_cost_usd=0.05, min_coverage=1.0
        ),
    )
    assert first.outcome in {
        ResearchOutcome.BUDGET,
        ResearchOutcome.PARTIELLE,
        ResearchOutcome.AUCUNE_SOURCE,
    }
    assert classify_research_outcome(
        first.stop_reason, source_count=len(first.sources)
    ) in {
        ResearchOutcome.BUDGET,
        ResearchOutcome.PARTIELLE,
        ResearchOutcome.AUCUNE_SOURCE,
    }
    job = research.workers.get(first.job_id)
    assert job.status == WorkerStatus.CHECKPOINTED

    # Reprise job with higher budget
    second = research.run(
        first.question,
        job_id=first.job_id,
        profile_id=job.profile_id,
        families=["corpus", "web"],
        budget=ResearchBudget(
            max_queries=10, max_steps=12, max_cost_usd=0.5, min_coverage=1.0
        ),
    )
    assert second.job_id == first.job_id
    assert second.checkpoints >= first.checkpoints
    assert second.cost["queries_used"] >= first.cost["queries_used"]

    # Annulation
    steps = {"n": 0}

    def _cancel_after_first() -> bool:
        steps["n"] += 1
        return steps["n"] > 1

    cancelled = research.run(
        "another obscure topic for cancel",
        profile_id=uuid4(),
        families=["corpus", "web"],
        budget=ResearchBudget(max_queries=8, min_coverage=1.0),
        cancel_check=_cancel_after_first,
    )
    assert cancelled.stop_reason == StopReason.CANCELLED
    assert cancelled.outcome == ResearchOutcome.ANNULATION

    # Explicit cancel on an in-flight (checkpointed) job
    pending = research.run(
        "zxqwv cancelme uniqueaspectgamma",
        profile_id=uuid4(),
        families=["corpus", "web"],
        budget=ResearchBudget(
            max_queries=1, max_steps=2, max_cost_usd=0.02, min_coverage=1.0
        ),
    )
    assert research.workers.get(pending.job_id).status == WorkerStatus.CHECKPOINTED
    payload = research.cancel(pending.job_id)
    assert payload["outcome"] == ResearchOutcome.ANNULATION.value
    assert payload.get("already_terminal") is False

    # Complete a genuine two-publisher fixture, then prove cancellation cannot
    # rewrite the completed outcome. Demo corpus must not satisfy coverage.
    from double_miroir.domain.entities import Source, SourceKind, SourceSpan
    def _two_publishers(family, query, **kwargs):
        rows = []
        for uri,text in [("https://a.example/atlas", "Atlas latency measured during a trial."),
                         ("https://b.example/atlas", "Atlas latency reported in another benchmark.")]:
            source = Source(uri=uri, title=uri, kind=SourceKind.WEB,
                profile_id=kwargs.get("profile_id"), project_id=kwargs.get("project_id"),
                metadata={"family":"web_public","provider":"page_fetch","stub":False})
            rows.append((source,SourceSpan(source_id=source.id,start=0,end=len(text),text=text)))
        return rows
    monkeypatch.setattr("double_miroir.app.research.deep_search.search_family",_two_publishers)
    done = research.run("Atlas latency", profile_id=uuid4(), families=["web_public"],
        budget=ResearchBudget(max_queries=2, min_coverage=1.0))
    assert done.stop_reason == StopReason.COVERAGE_MET
    assert research.workers.get(done.job_id).status == WorkerStatus.COMPLETED
    done_payload = research.cancel(done.job_id)
    assert done_payload["outcome"] == ResearchOutcome.TERMINE.value
    assert done_payload.get("already_terminal") is True
    assert research.get_result(done.job_id).stop_reason == StopReason.COVERAGE_MET


def test_outcome_taxonomy_mapping():
    assert (
        classify_research_outcome(StopReason.COMPLETE, source_count=2)
        is ResearchOutcome.TERMINE
    )
    assert (
        classify_research_outcome(StopReason.COVERAGE_MET, source_count=1)
        is ResearchOutcome.TERMINE
    )
    assert (
        classify_research_outcome(StopReason.MAX_COST, source_count=3)
        is ResearchOutcome.BUDGET
    )
    assert (
        classify_research_outcome(StopReason.CANCELLED, source_count=1)
        is ResearchOutcome.ANNULATION
    )
    assert (
        classify_research_outcome(StopReason.COMPLETE, source_count=0)
        is ResearchOutcome.AUCUNE_SOURCE
    )
    assert (
        classify_research_outcome(None, source_count=0, engine_down=True)
        is ResearchOutcome.AUCUNE_SOURCE
    )
