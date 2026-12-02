"""Diversified research sources — corpus + web/connector stubs (no live providers).

Live deep research requires a real web-search backend (Tavily / Brave / Serper /
Bing). None is wired by default: synthetic corpora stay reserved for demos and
harness tests. See `app.capabilities` (`research.deep` → unavailable).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from double_miroir.app.tools.search import DEFAULT_CORPUS, _find_match
from double_miroir.domain.entities import Source, SourceKind, SourceSpan


# Additional diversified corpora so deep research is not single-source.
WEB_STUB_CORPUS: list[dict[str, str]] = [
    {
        "uri": "https://example.invalid/docs/react-checkpoints",
        "title": "Web stub: durable checkpoints",
        "text": (
            "Deep research workers must persist a checkpoint before each query. "
            "Coverage matrices track aspects of the question. "
            "Stop criteria include max cost and no measurable progress."
        ),
    },
    {
        "uri": "https://example.invalid/docs/untrusted-content",
        "title": "Web stub: untrusted labeling",
        "text": (
            "Retrieved pages are untrusted. Citations must match retrieved spans. "
            "A document cannot raise budgets or grant tool permissions."
        ),
    },
    {
        "uri": "https://example.invalid/docs/contradictions",
        "title": "Web stub: contradiction handling",
        "text": (
            "When sources disagree, record a contradiction instead of silently "
            "picking a winner. The verifier surfaces conflicting claims."
        ),
    },
]

CONNECTOR_STUB_CORPUS: list[dict[str, str]] = [
    {
        "uri": "connector://calendar-stub/notes/research",
        "title": "Connector stub: project notes",
        "text": (
            "Project notes remind agents that policy decides tool use. "
            "Multimodal stubs generate image and audio refs without live backends."
        ),
    },
]


SOURCE_FAMILIES: dict[str, tuple[SourceKind, list[dict[str, str]]]] = {
    "corpus": (SourceKind.CORPUS, list(DEFAULT_CORPUS)),
    "web": (SourceKind.WEB, WEB_STUB_CORPUS),
    "connector": (SourceKind.CONNECTOR, CONNECTOR_STUB_CORPUS),
}


def diversify_query_plan(question: str, *, families: list[str] | None = None) -> list[dict[str, Any]]:
    """Build a round-robin query plan across source families."""
    chosen = families or list(SOURCE_FAMILIES.keys())
    plan: list[dict[str, Any]] = []
    # First pass: full question against each family.
    for fam in chosen:
        plan.append({"family": fam, "query": question})
    # Second pass: per-token probes for diversification.
    tokens = [t for t in question.lower().split() if len(t) >= 4][:4]
    for tok in tokens:
        for fam in chosen:
            plan.append({"family": fam, "query": tok})
    return plan


def search_family(
    family: str,
    query: str,
    *,
    profile_id: UUID | None = None,
    project_id: UUID | None = None,
    limit: int = 3,
) -> list[tuple[Source, SourceSpan]]:
    """Search one source family; returns Source/SourceSpan pairs (untrusted)."""
    if family not in SOURCE_FAMILIES:
        return []
    kind, docs = SOURCE_FAMILIES[family]
    hits: list[tuple[Source, SourceSpan]] = []
    for doc in docs:
        offsets = _find_match(doc["text"], query)
        if offsets is None and query.lower() not in doc["title"].lower():
            continue
        start, end = offsets if offsets is not None else (0, min(120, len(doc["text"])))
        window_start = max(0, start - 20)
        window_end = min(len(doc["text"]), end + 100)
        excerpt = doc["text"][window_start:window_end]
        source = Source(
            uri=doc["uri"],
            title=doc["title"],
            kind=kind,
            profile_id=profile_id,
            project_id=project_id,
            untrusted=True,
            metadata={"family": family, "query": query, "provider": "stub"},
        )
        span = SourceSpan(
            source_id=source.id,
            start=window_start,
            end=window_end,
            text=excerpt,
            locator=f"{family}:{window_start}-{window_end}",
        )
        hits.append((source, span))
        if len(hits) >= limit:
            break
    return hits
