"""Bounded personal-use crawl — anti-loop ceilings, not product policy."""

from __future__ import annotations

from uuid import uuid4

from double_miroir.app.research.crawl import (
    BoundedCrawler,
    CrawlLimits,
    extract_links,
    normalize_url,
)
from double_miroir.app.research.deep_search import DeepResearchService
from double_miroir.app.research.web_public import PublicWebBackend, set_public_backend
from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.domain.entities import ResearchBudget
from double_miroir.workers.base import DurableWorkerStore


SEED = """
<html><head><title>Seed page</title></head>
<body>
  <p>Orchestrator advances the ReAct state machine on the seed page.</p>
  <a href="/child-a">Child A</a>
  <a href="/child-b">Child B</a>
  <a href="https://other.invalid/escape">Offsite</a>
</body></html>
"""

CHILD_A = """
<html><head><title>Child A</title></head>
<body>
  <p>Child A discusses untrusted citations and retrieved spans.</p>
  <a href="/grandchild">Grandchild</a>
</body></html>
"""

CHILD_B = """
<html><head><title>Child B</title></head>
<body><p>Child B covers durable checkpoints before each query.</p></body></html>
"""

GRANDCHILD = """
<html><head><title>Grandchild</title></head>
<body><p>Grandchild depth-two content about coverage matrices.</p></body></html>
"""

ROBOTS_ALLOW = "User-agent: *\nAllow: /\n"
ROBOTS_DISALLOW_CHILD = "User-agent: *\nDisallow: /child-a\nAllow: /\n"

PAGES = {
    "https://example.org/": SEED,
    "https://example.org/child-a": CHILD_A,
    "https://example.org/child-b": CHILD_B,
    "https://example.org/grandchild": GRANDCHILD,
}


def _fetch(robots_body: str = ROBOTS_ALLOW):
    def _inner(url: str) -> tuple[int, str, str]:
        if url.rstrip("/").endswith("robots.txt") or url.endswith("/robots.txt"):
            return 200, "text/plain", robots_body
        key = url if url in PAGES else url.rstrip("/")
        if key == "https://example.org":
            key = "https://example.org/"
        body = PAGES.get(key) or PAGES.get(key + "/") or PAGES.get(key.rstrip("/"))
        if body is None:
            return 404, "text/plain", ""
        return 200, "text/html", body

    return _inner


def test_normalize_and_extract_links():
    assert normalize_url("/x", base="https://example.org/a") == "https://example.org/x"
    assert normalize_url("mailto:a@b.c") is None
    links = extract_links(SEED, base="https://example.org/", limit=10)
    assert "https://example.org/child-a" in links
    assert "https://example.org/child-b" in links


def test_crawl_limits_clamped_are_anti_loop_not_tiny():
    # Generous personal defaults survive clamp.
    base = CrawlLimits().clamped()
    assert base.max_depth >= 4
    assert base.max_pages >= 100
    # Absolute anti-loop ceiling still applies (not unbounded).
    huge = CrawlLimits(max_depth=10_000, max_pages=1_000_000, timeout_s=9999).clamped()
    assert huge.max_depth == 32
    assert huge.max_pages == 5_000
    assert huge.timeout_s == 600.0


def test_crawl_same_site_and_depth():
    crawler = BoundedCrawler(
        fetch_fn=_fetch(),
        limits=CrawlLimits(max_depth=1, max_pages=10, timeout_s=5, same_site=True),
    )
    pages = crawler.crawl(["https://example.org/"])
    uris = {p.uri.rstrip("/") for p in pages}
    assert "https://example.org" in uris or "https://example.org/" in {p.uri for p in pages}
    assert any(p.uri.rstrip("/").endswith("/child-a") for p in pages)
    assert any(p.uri.rstrip("/").endswith("/child-b") for p in pages)
    # Offsite skipped under same_site.
    assert not any("other.invalid" in p.uri for p in pages)
    # Depth-2 grandchild not fetched when max_depth=1.
    assert not any(p.uri.rstrip("/").endswith("/grandchild") for p in pages)
    child = next(p for p in pages if p.uri.rstrip("/").endswith("/child-a"))
    assert child.depth == 1
    assert child.from_uri is not None
    assert child.excerpt
    assert child.title


def test_crawl_respects_robots_when_enabled():
    crawler = BoundedCrawler(
        fetch_fn=_fetch(ROBOTS_DISALLOW_CHILD),
        limits=CrawlLimits(
            max_depth=1, max_pages=10, respect_robots=True, same_site=True
        ),
    )
    pages = crawler.crawl(["https://example.org/"])
    assert not any(p.uri.rstrip("/").endswith("/child-a") for p in pages)
    assert any(p.uri.rstrip("/").endswith("/child-b") for p in pages)


def test_crawl_max_pages_cap():
    crawler = BoundedCrawler(
        fetch_fn=_fetch(),
        limits=CrawlLimits(max_depth=4, max_pages=2, same_site=True),
    )
    pages = crawler.crawl(["https://example.org/"])
    assert len(pages) <= 2


def test_backend_search_crawl_enriches_hits():
    backend = PublicWebBackend(fetch_fn=_fetch(), allow_network=False, stub_fallback=False)
    hits = backend.search(
        "unused",
        limit=10,
        enrich_pages=False,
        crawl=True,
        crawl_limits=CrawlLimits(max_depth=1, max_pages=8, same_site=True),
        seed_urls=["https://example.org/"],
    )
    assert hits
    assert any(h.provider == "web_crawl" for h in hits)
    assert any(h.depth == 1 for h in hits if h.depth is not None)
    assert all(h.uri and h.title is not None and h.excerpt is not None for h in hits)


def test_deep_research_sources_include_crawl_metadata():
    def combined(url: str) -> tuple[int, str, str]:
        if "duckduckgo.com/html" in url:
            return (
                200,
                "text/html",
                '<html><body><a class="result__a" href="https://example.org/">'
                "Seed</a><div class=\"result__snippet\">ReAct orchestrator</div>"
                "</body></html>",
            )
        if "wikipedia.org" in url:
            return 404, "text/plain", ""
        return _fetch()(url)

    set_public_backend(
        PublicWebBackend(fetch_fn=combined, allow_network=False, stub_fallback=False)
    )
    try:
        evidence = EvidenceRegister()
        research = DeepResearchService(evidence=evidence, workers=DurableWorkerStore())
        result = research.run(
            "ReAct orchestrator untrusted citations checkpoints",
            profile_id=uuid4(),
            run_id=uuid4(),
            families=["web_public"],
            budget=ResearchBudget(
                max_queries=3, max_steps=5, min_coverage=0.2, max_cost_usd=0.2
            ),
        )
        assert result.sources
        src = result.sources[0]
        assert src["uri"] and src["title"] and src["excerpt"]
        assert src["retrieved_at"] and src["span_id"]
        assert src.get("stub") is False
        # Crawl / public metadata preserved on consulted hits.
        assert any(
            s.get("family") in {"web_public", "web_crawl"} or s.get("provider")
            for s in result.sources
        )
        # Retrieval is consulted-only; affirmations require evidence.cite.
        consulted = [e for e in evidence.list_entries() if e.tool_name == "research.deep"]
        assert consulted
        assert all(e.citation_id is None for e in consulted)
        cite = evidence.cite(
            span_id=consulted[0].span_id,
            claim="ReAct orchestrator advances checkpoints",
        )
        assert cite.claim
    finally:
        set_public_backend(None)


def test_stub_fallback_explicitly_marked():
    backend = PublicWebBackend(
        allow_network=False,
        stub_fallback=True,
        fetch_fn=lambda u: (0, "", ""),
    )
    hits = backend.search("anything", limit=2, crawl=False)
    assert hits
    assert all(h.stub for h in hits)
    assert all(h.provider == "stub_fallback" for h in hits)
