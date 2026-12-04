"""Public-web research backend — no paid search API key required.

Engines (free / public):
1. DuckDuckGo HTML results page (link discovery)
2. Wikipedia OpenSearch + REST summary (stable structured hits)
3. Direct page fetch + lightweight HTML→text extraction

Network failures return an empty list unless an explicit stub fallback is enabled
via ``DM_RESEARCH_STUB_FALLBACK=1`` (demo only — never presented as qualified).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html import unescape
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx

from double_miroir.app.research.sources import WEB_STUB_CORPUS
from double_miroir.app.research.investigation import trace_engine, check_cancel


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class PublicHit:
    uri: str
    title: str
    excerpt: str
    retrieved_at: datetime = field(default_factory=_utcnow)
    provider: str = "public_web"
    stub: bool = False
    depth: int | None = None
    from_uri: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "uri": self.uri,
            "title": self.title,
            "excerpt": self.excerpt,
            "retrieved_at": self.retrieved_at.isoformat(),
            "provider": self.provider,
            "stub": self.stub,
            "depth": self.depth,
            "from_uri": self.from_uri,
        }


_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_RE = re.compile(r"(?is)<(script|style|noscript).*?>.*?</\1>")
_WS_RE = re.compile(r"\s+")
_TITLE_RE = re.compile(r"(?is)<title[^>]*>(.*?)</title>")
_RESULT_LINK_RE = re.compile(
    r'(?is)<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>'
)
_RESULT_SNIPPET_RE = re.compile(
    r'(?is)<a[^>]+class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</a>|'
    r'<div[^>]+class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</div>'
)


def html_to_text(html: str, *, max_chars: int = 12_000) -> str:
    text = _SCRIPT_RE.sub(" ", html or "")
    text = _TAG_RE.sub(" ", text)
    text = unescape(text)
    text = _WS_RE.sub(" ", text).strip()
    if len(text) > max_chars:
        text = text[:max_chars]
    return text


def extract_title(html: str, fallback: str = "") -> str:
    m = _TITLE_RE.search(html or "")
    if not m:
        return fallback
    return _WS_RE.sub(" ", unescape(_TAG_RE.sub("", m.group(1)))).strip() or fallback


def _unwrap_ddg_redirect(href: str) -> str:
    """DuckDuckGo HTML wraps outbound links as /l/?uddg=<url>."""
    raw = unescape(href or "").strip()
    if not raw:
        return ""
    if raw.startswith("//"):
        raw = "https:" + raw
    parsed = urlparse(raw)
    if "duckduckgo.com" in (parsed.netloc or "") and parsed.path.startswith("/l"):
        qs = parse_qs(parsed.query)
        target = (qs.get("uddg") or qs.get("u") or [""])[0]
        if target:
            return unquote(target)
    return raw


class PublicWebBackend:
    """Fetch/search without Tavily/Brave/Serper/Bing API keys."""

    def __init__(
        self,
        *,
        timeout: float = 12.0,
        user_agent: str = "Double-MiroirResearch/0.9 (+https://localhost; personal-agent)",
        transport: httpx.BaseTransport | None = None,
        allow_network: bool | None = None,
        stub_fallback: bool | None = None,
        fetch_fn: Callable[[str], tuple[int, str, str]] | None = None,
    ) -> None:
        self.timeout = timeout
        self.user_agent = user_agent
        self._transport = transport
        if allow_network is None:
            allow_network = os.environ.get("DM_RESEARCH_OFFLINE", "0") != "1"
        self.allow_network = allow_network
        if stub_fallback is None:
            stub_fallback = os.environ.get("DM_RESEARCH_STUB_FALLBACK", "0") == "1"
        self.stub_fallback = stub_fallback
        self._fetch_fn = fetch_fn  # (url) -> (status, content_type, body)

    def _client(self) -> httpx.Client:
        kwargs: dict[str, Any] = {
            "timeout": self.timeout,
            "follow_redirects": True,
            "headers": {
                "User-Agent": self.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                "Accept-Language": "fr,en;q=0.8",
            },
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.Client(**kwargs)

    def _get(self, url: str) -> tuple[int, str, str]:
        check_cancel()
        if self._fetch_fn is not None:
            return self._fetch_fn(url)
        if not self.allow_network:
            return 0, "", ""
        with self._client() as client:
            resp = client.get(url)
            ctype = resp.headers.get("content-type", "")
            return resp.status_code, ctype, resp.text

    def search_duckduckgo(self, query: str, *, limit: int = 5) -> list[PublicHit]:
        q = (query or "").strip()
        if not q:
            return []
        from urllib.parse import quote_plus

        url = f"https://html.duckduckgo.com/html/?q={quote_plus(q)}"
        try:
            status, _ctype, body = self._get(url)
        except Exception:
            trace_engine("duckduckgo", "unavailable")
            return []
        if status != 200 or not body:
            trace_engine("duckduckgo", "unavailable")
            return []
        hits: list[PublicHit] = []
        snippets = [
            html_to_text(a or b or "", max_chars=400)
            for a, b in _RESULT_SNIPPET_RE.findall(body)
        ]
        for i, (href, title_html) in enumerate(_RESULT_LINK_RE.findall(body)):
            target = _unwrap_ddg_redirect(href)
            if not target or not target.startswith("http"):
                continue
            title = html_to_text(title_html, max_chars=200)
            excerpt = snippets[i] if i < len(snippets) else ""
            if not excerpt:
                excerpt = title
            hits.append(
                PublicHit(
                    uri=target,
                    title=title or target,
                    excerpt=excerpt,
                    provider="duckduckgo_html",
                )
            )
            if len(hits) >= limit:
                break
        valid_empty = any(marker in body.lower() for marker in
                          ("no results", "no more results", "aucun résultat", "result--no-result"))
        trace_engine("duckduckgo", "hits" if hits else "empty" if valid_empty else "unavailable")
        return hits

    def search_wikipedia(self, query: str, *, limit: int = 4, lang: str = "fr") -> list[PublicHit]:
        q = (query or "").strip()
        if not q:
            return []
        from urllib.parse import quote

        api = (
            f"https://{lang}.wikipedia.org/w/api.php"
            f"?action=opensearch&search={quote(q)}&limit={limit}&namespace=0&format=json"
        )
        try:
            status, _ctype, body = self._get(api)
        except Exception:
            trace_engine("wikipedia_"+lang, "unavailable")
            return []
        if status != 200 or not body:
            trace_engine("wikipedia_"+lang, "unavailable")
            # Try English as secondary locale.
            if lang != "en":
                return self.search_wikipedia(query, limit=limit, lang="en")
            return []
        import json

        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            trace_engine("wikipedia_"+lang, "unavailable")
            return []
        if not isinstance(data, list) or len(data) < 4:
            trace_engine("wikipedia_"+lang, "unavailable")
            return []
        titles = list(data[1] or [])
        descs = list(data[2] or [])
        urls = list(data[3] or [])
        hits: list[PublicHit] = []
        for i, title in enumerate(titles):
            uri = urls[i] if i < len(urls) else ""
            if not uri:
                continue
            excerpt = descs[i] if i < len(descs) else ""
            fetched_summary = False
            if not excerpt:
                # Enrich via REST summary when description empty.
                summary = self._wikipedia_summary(title, lang=lang)
                if summary:
                    excerpt = summary
                    fetched_summary = True
            hits.append(
                PublicHit(
                    uri=uri,
                    title=str(title),
                    excerpt=str(excerpt or title),
                    provider="wikipedia_summary" if fetched_summary else f"wikipedia_{lang}",
                )
            )
            if len(hits) >= limit:
                break
        trace_engine("wikipedia_"+lang, "hits" if hits else "empty")
        if not hits and lang != "en":
            return self.search_wikipedia(query, limit=limit, lang="en")
        return hits

    def _wikipedia_summary(self, title: str, *, lang: str) -> str:
        from urllib.parse import quote

        url = f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{quote(title)}"
        try:
            status, _ctype, body = self._get(url)
        except Exception:
            return ""
        if status != 200 or not body:
            return ""
        import json

        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            return ""
        return str(data.get("extract") or "")[:800]

    def fetch_page(self, uri: str, *, title_hint: str = "") -> PublicHit | None:
        if not uri or not uri.startswith("http"):
            return None
        try:
            status, ctype, body = self._get(uri)
        except Exception:
            return None
        if status != 200 or not body:
            return None
        if "html" not in (ctype or "") and "<html" not in body[:200].lower():
            # Still try to treat as text.
            text = body[:4000]
            return PublicHit(
                uri=uri,
                title=title_hint or uri,
                excerpt=text[:800],
                provider="page_fetch",
            )
        title = extract_title(body, fallback=title_hint or uri)
        text = html_to_text(body, max_chars=10_000)
        if not text:
            return None
        return PublicHit(
            uri=uri,
            title=title,
            excerpt=text[:1200],
            provider="page_fetch",
        )

    def search(
        self,
        query: str,
        *,
        limit: int = 6,
        enrich_pages: bool = True,
        crawl: bool | None = None,
        crawl_limits: Any | None = None,
        seed_urls: list[str] | None = None,
    ) -> list[PublicHit]:
        """Discover URLs, optionally enrich, then run a bounded same-site crawl."""
        from double_miroir.app.research.crawl import BoundedCrawler, CrawlLimits

        if crawl is None:
            crawl = os.environ.get("DM_RESEARCH_CRAWL", "1") != "0"

        discovered: list[PublicHit] = []
        seen: set[str] = set()

        def _add(rows: list[PublicHit]) -> None:
            for hit in rows:
                key = hit.uri.rstrip("/")
                if key in seen:
                    continue
                seen.add(key)
                discovered.append(hit)

        for seed in seed_urls or []:
            if seed.startswith("http"):
                _add(
                    [
                        PublicHit(
                            uri=seed,
                            title=seed,
                            excerpt="",
                            provider="seed_url",
                        )
                    ]
                )

        if not self.allow_network and self._fetch_fn is None:
            trace_engine("public_web", "unavailable")
        if self.allow_network or self._fetch_fn is not None:
            _add(self.search_duckduckgo(query, limit=limit))
            if len(discovered) < limit:
                _add(self.search_wikipedia(query, limit=max(2, limit - len(discovered))))

        enriched: list[PublicHit] = []
        for hit in discovered[: max(limit, 4)]:
            check_cancel()
            if enrich_pages and hit.provider.startswith("duckduckgo"):
                page = self.fetch_page(hit.uri, title_hint=hit.title)
                if page is not None and page.excerpt.strip():
                    page.title = page.title or hit.title
                    enriched.append(page)
                    continue
            enriched.append(hit)

        if crawl and enriched and (self.allow_network or self._fetch_fn is not None):
            # User-configured budget (env / explicit); only anti-loop clamp applied.
            base = crawl_limits if crawl_limits is not None else CrawlLimits.from_env()
            limits = base.clamped()
            crawler = BoundedCrawler(
                fetch_fn=self._get,
                user_agent=self.user_agent,
                limits=limits,
            )
            seeds = [h.uri for h in enriched if h.uri.startswith("http")]
            crawled = crawler.crawl(seeds)
            for page in crawled:
                key = page.uri.rstrip("/")
                if key in seen and page.depth == 0:
                    # Prefer crawled body for seed pages when richer.
                    for i, hit in enumerate(enriched):
                        if hit.uri.rstrip("/") == key and len(page.excerpt) > len(hit.excerpt):
                            enriched[i] = PublicHit(
                                uri=page.uri,
                                title=page.title or hit.title,
                                excerpt=page.excerpt,
                                retrieved_at=page.retrieved_at,
                                provider="web_crawl",
                                stub=page.stub,
                                depth=page.depth,
                                from_uri=page.from_uri,
                            )
                    continue
                if key in seen:
                    continue
                seen.add(key)
                enriched.append(
                    PublicHit(
                        uri=page.uri,
                        title=page.title,
                        excerpt=page.excerpt,
                        retrieved_at=page.retrieved_at,
                        provider="web_crawl",
                        stub=page.stub,
                        depth=page.depth,
                        from_uri=page.from_uri,
                    )
                )

        if enriched:
            return enriched[:limit]

        if self.stub_fallback:
            out: list[PublicHit] = []
            for doc in WEB_STUB_CORPUS[:limit]:
                out.append(
                    PublicHit(
                        uri=doc["uri"],
                        title=doc["title"],
                        excerpt=doc["text"][:800],
                        provider="stub_fallback",
                        stub=True,
                        depth=0,
                    )
                )
            return out
        return []


_DEFAULT_BACKEND: PublicWebBackend | None = None


def get_public_backend() -> PublicWebBackend:
    global _DEFAULT_BACKEND
    if _DEFAULT_BACKEND is None:
        _DEFAULT_BACKEND = PublicWebBackend()
    return _DEFAULT_BACKEND


def set_public_backend(backend: PublicWebBackend | None) -> None:
    """Test hook to inject a mocked backend."""
    global _DEFAULT_BACKEND
    _DEFAULT_BACKEND = backend
