"""Diversified research sources — public web + bounded crawl + local corpus.

Live deep research uses ``web_public`` (DuckDuckGo HTML + Wikipedia + page fetch
+ bounded same-site crawl) without paid search API keys. Synthetic ``web`` /
``connector`` corpora remain available for offline demos when
``DM_RESEARCH_STUB_FALLBACK=1`` or when the caller explicitly requests those
families — always marked ``stub=True``.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from double_miroir.app.tools.search import DEFAULT_CORPUS, _find_match
from double_miroir.domain.entities import Source, SourceKind, SourceSpan


# Additional diversified corpora so deep research is not single-source offline.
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
    "web": (SourceKind.WEB, WEB_STUB_CORPUS),  # synthetic — demo only
    "connector": (SourceKind.CONNECTOR, CONNECTOR_STUB_CORPUS),
}

# Normal deep research never plans against demo corpora.
DEFAULT_FAMILIES: list[str] = ["web_public"]


def diversify_query_plan(question: str, *, families: list[str] | None = None) -> list[dict[str, Any]]:
    """Build a round-robin query plan across source families (host-deterministic).

    Catalog ``research.plan@10.1.0`` documents the LLM schema; the default path
    stays host-side so simple research never pays for a plan aux. Each step
    carries prompt meta for tracing without inventing sources.
    """
    from double_miroir.app.prompt.catalog import RESEARCH_PLAN_V1

    from double_miroir.app.research.investigation import aspects_for
    chosen = list(dict.fromkeys(families or DEFAULT_FAMILIES))
    plan: list[dict[str, Any]] = []
    for fam in chosen:
        plan.append({"family": fam, "query": question, "gap": "full_question", "stop": "family_round"})
    facets = aspects_for(question)
    anchor = facets[0].label
    for variant in ("", " evidence sources", " limitations contradictions"):
        for facet in facets:
            focus = facet.label
            query = f"{anchor} {focus}".strip() if focus != anchor else anchor
            for fam in chosen:
                candidate = (query + variant).strip()
                if any(step["family"] == fam and step["query"] == candidate for step in plan):
                    continue
                plan.append({"family": fam, "query": candidate, "gap": facet.key,
                             "stop": "adaptive_gap", "variant": variant.strip()})
    plan = plan[:96]
    meta = RESEARCH_PLAN_V1.meta()
    meta["mode"] = "host_deterministic"
    for step in plan:
        step["prompt_meta"] = dict(meta)
    return plan


def _hits_from_docs(
    *,
    kind: SourceKind,
    docs: list[dict[str, str]],
    query: str,
    profile_id: UUID | None,
    project_id: UUID | None,
    limit: int,
    family: str,
    stub: bool = False,
) -> list[tuple[Source, SourceSpan]]:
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
            metadata={
                "family": family,
                "query": query,
                "provider": "stub" if stub else family,
                "stub": stub,
            },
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


def search_web_public(
    query: str,
    *,
    profile_id: UUID | None = None,
    project_id: UUID | None = None,
    limit: int = 3,
    crawl: bool = True,
    seed_urls: list[str] | None = None,
) -> list[tuple[Source, SourceSpan]]:
    """Live public-web search + user-bounded crawl (DuckDuckGo / Wikipedia seeds)."""
    from double_miroir.app.research.web_public import get_public_backend

    backend = get_public_backend()
    public_hits = backend.search(
        query,
        limit=limit,
        enrich_pages=True,
        crawl=crawl,
        seed_urls=seed_urls,
    )
    out: list[tuple[Source, SourceSpan]] = []
    for hit in public_hits:
        if hit.stub:
            continue  # explicit demo families only, never a public result
        text = hit.excerpt or hit.title
        family = "web_crawl" if hit.provider == "web_crawl" else "web_public"
        source = Source(
            uri=hit.uri,
            title=hit.title,
            kind=SourceKind.WEB,
            profile_id=profile_id,
            project_id=project_id,
            retrieved_at=hit.retrieved_at,
            untrusted=True,
            metadata={
                "family": family,
                "query": query,
                "provider": hit.provider,
                "stub": hit.stub,
                "retrieved_at": hit.retrieved_at.isoformat(),
                "depth": hit.depth,
                "from_uri": hit.from_uri,
            },
        )
        span = SourceSpan(
            source_id=source.id,
            start=0,
            end=len(text),
            text=text,
            locator=f"{family}:{hit.uri}",
        )
        out.append((source, span))
        if len(out) >= limit:
            break
    return out


def search_family(
    family: str,
    query: str,
    *,
    profile_id: UUID | None = None,
    project_id: UUID | None = None,
    limit: int = 3,
) -> list[tuple[Source, SourceSpan]]:
    """Search one source family; returns Source/SourceSpan pairs (untrusted)."""
    if family in {"web_public", "web_crawl"}:
        # Personal use: surface more crawl hits than the tiny stub default.
        return search_web_public(
            query,
            profile_id=profile_id,
            project_id=project_id,
            limit=max(limit, 16),
            crawl=True,
        )
    if family not in SOURCE_FAMILIES:
        return []
    kind, docs = SOURCE_FAMILIES[family]
    stub = family in {"web", "connector", "corpus"}
    return _hits_from_docs(
        kind=kind,
        docs=docs,
        query=query,
        profile_id=profile_id,
        project_id=project_id,
        limit=limit,
        family=family,
        stub=stub,
    )
