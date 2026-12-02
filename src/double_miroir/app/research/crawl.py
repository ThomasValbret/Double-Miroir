"""Bounded web crawl — no paid API, user-configured ceilings, optional robots.txt.

Personal-use agent: the user chooses how far to crawl. Ceilings exist only to
prevent accidental infinite loops (depth / page / byte / timeout), with high
defaults — not a multi-tenant product policy. Stub fallbacks must set
``stub=True``. No content censorship.
"""

from __future__ import annotations

import os
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

from double_miroir.app.research.web_public import (
    PublicHit,
    extract_title,
    html_to_text,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


_HREF_RE = re.compile(r'(?is)<a[^>]+href=["\']([^"\']+)["\']')

# Anti-loop absolute ceilings only (far above normal personal defaults).
_ABS_MAX_DEPTH = 32
_ABS_MAX_PAGES = 5_000
_ABS_MAX_BYTES = 50_000_000
_ABS_MAX_TIMEOUT_S = 600.0
_ABS_MAX_LINKS_PER_PAGE = 500


@dataclass(frozen=True)
class CrawlLimits:
    """User-facing crawl budget. Defaults are generous; override via fields or env."""

    max_depth: int = 4
    max_pages: int = 100
    max_bytes: int = 2_000_000
    timeout_s: float = 60.0
    same_site: bool = True
    allow_hosts: frozenset[str] | None = None
    respect_robots: bool = True
    max_links_per_page: int = 50

    @classmethod
    def from_env(cls) -> "CrawlLimits":
        """Build limits from DM_CRAWL_* env vars (personal agent knobs)."""
        same_site = os.environ.get("DM_CRAWL_SAME_SITE", "1") != "0"
        respect_robots = os.environ.get("DM_CRAWL_RESPECT_ROBOTS", "1") != "0"
        allow_raw = os.environ.get("DM_CRAWL_ALLOW_HOSTS", "").strip()
        allow_hosts = (
            frozenset(h.strip().lower() for h in allow_raw.split(",") if h.strip())
            if allow_raw
            else None
        )
        return cls(
            max_depth=_env_int("DM_CRAWL_MAX_DEPTH", 4),
            max_pages=_env_int("DM_CRAWL_MAX_PAGES", 100),
            max_bytes=_env_int("DM_CRAWL_MAX_BYTES", 2_000_000),
            timeout_s=_env_float("DM_CRAWL_TIMEOUT_S", 60.0),
            same_site=same_site,
            allow_hosts=allow_hosts,
            respect_robots=respect_robots,
            max_links_per_page=_env_int("DM_CRAWL_MAX_LINKS_PER_PAGE", 50),
        )

    def clamped(self) -> "CrawlLimits":
        """Normalize values and apply anti-loop absolute ceilings only."""
        return CrawlLimits(
            max_depth=max(0, min(int(self.max_depth), _ABS_MAX_DEPTH)),
            max_pages=max(1, min(int(self.max_pages), _ABS_MAX_PAGES)),
            max_bytes=max(1_000, min(int(self.max_bytes), _ABS_MAX_BYTES)),
            timeout_s=max(0.5, min(float(self.timeout_s), _ABS_MAX_TIMEOUT_S)),
            same_site=bool(self.same_site),
            allow_hosts=self.allow_hosts,
            respect_robots=bool(self.respect_robots),
            max_links_per_page=max(1, min(int(self.max_links_per_page), _ABS_MAX_LINKS_PER_PAGE)),
        )


@dataclass
class CrawlPage:
    uri: str
    title: str
    excerpt: str
    depth: int
    from_uri: str | None = None
    retrieved_at: datetime = field(default_factory=_utcnow)
    robots_allowed: bool = True
    stub: bool = False
    content_bytes: int = 0

    def to_hit(self) -> PublicHit:
        return PublicHit(
            uri=self.uri,
            title=self.title,
            excerpt=self.excerpt,
            retrieved_at=self.retrieved_at,
            provider="web_crawl",
            stub=self.stub,
            depth=self.depth,
            from_uri=self.from_uri,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "uri": self.uri,
            "title": self.title,
            "excerpt": self.excerpt,
            "retrieved_at": self.retrieved_at.isoformat(),
            "provider": "web_crawl",
            "stub": self.stub,
            "depth": self.depth,
            "from_uri": self.from_uri,
            "robots_allowed": self.robots_allowed,
            "content_bytes": self.content_bytes,
        }


def normalize_url(url: str, *, base: str | None = None) -> str | None:
    raw = (url or "").strip()
    if not raw or raw.startswith(("#", "mailto:", "javascript:", "data:")):
        return None
    if base:
        raw = urljoin(base, raw)
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        return None
    if not parsed.netloc:
        return None
    # Drop fragment; keep query (may be meaningful).
    clean = urlunparse(
        (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path or "/", parsed.params, parsed.query, "")
    )
    return clean


def extract_links(html: str, *, base: str, limit: int = 20) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for href in _HREF_RE.findall(html or ""):
        uri = normalize_url(href, base=base)
        if uri is None or uri in seen:
            continue
        seen.add(uri)
        out.append(uri)
        if len(out) >= limit:
            break
    return out


def host_of(url: str) -> str:
    return (urlparse(url).netloc or "").lower()


class RobotsCache:
    """Per-host robots.txt cache using stdlib RobotFileParser."""

    def __init__(
        self,
        *,
        fetch_fn: Callable[[str], tuple[int, str, str]],
        user_agent: str,
    ) -> None:
        self._fetch = fetch_fn
        self.user_agent = user_agent
        self._parsers: dict[str, RobotFileParser | None] = {}

    def allowed(self, url: str) -> bool:
        host = host_of(url)
        if not host:
            return False
        if host not in self._parsers:
            robots_url = f"{urlparse(url).scheme}://{host}/robots.txt"
            rp = RobotFileParser()
            try:
                status, _ctype, body = self._fetch(robots_url)
                if status == 200 and body:
                    rp.parse(body.splitlines())
                    self._parsers[host] = rp
                else:
                    # Missing / unreachable robots.txt → allow (common polite default
                    # when the file is absent; still bounded by crawl caps).
                    self._parsers[host] = None
            except Exception:
                self._parsers[host] = None
        parser = self._parsers[host]
        if parser is None:
            return True
        try:
            return bool(parser.can_fetch(self.user_agent, url))
        except Exception:
            return True


class BoundedCrawler:
    """BFS crawl with hard caps — never unlimited."""

    def __init__(
        self,
        *,
        fetch_fn: Callable[[str], tuple[int, str, str]],
        user_agent: str = "Double-MiroirResearch/0.9 (+https://localhost; personal-agent)",
        limits: CrawlLimits | None = None,
    ) -> None:
        self._fetch = fetch_fn
        self.user_agent = user_agent
        self.limits = (limits or CrawlLimits()).clamped()
        self._robots = RobotsCache(fetch_fn=fetch_fn, user_agent=user_agent)

    def _host_ok(self, url: str, *, seed_host: str | None) -> bool:
        host = host_of(url)
        if not host:
            return False
        if self.limits.allow_hosts is not None:
            return host in self.limits.allow_hosts
        if self.limits.same_site and seed_host:
            # Allow exact host or subdomain of seed host.
            return host == seed_host or host.endswith("." + seed_host)
        return True

    def crawl(self, seeds: list[str]) -> list[CrawlPage]:
        limits = self.limits
        queue: deque[tuple[str, int, str | None]] = deque()
        seen: set[str] = set()
        pages: list[CrawlPage] = []
        seed_hosts: dict[str, str] = {}
        deadline = time.monotonic() + limits.timeout_s

        for seed in seeds:
            uri = normalize_url(seed)
            if uri is None:
                continue
            seed_hosts[uri] = host_of(uri)
            queue.append((uri, 0, None))

        while queue and len(pages) < limits.max_pages:
            if time.monotonic() >= deadline:
                break
            url, depth, parent = queue.popleft()
            if url in seen:
                continue
            seen.add(url)
            seed_host = None
            # Tie host policy to the originating seed host when possible.
            for s, h in seed_hosts.items():
                if host_of(url) == h or host_of(url).endswith("." + h) or url == s:
                    seed_host = h
                    break
            if seed_host is None and parent:
                seed_host = host_of(parent)
            if not self._host_ok(url, seed_host=seed_host):
                continue
            robots_ok = True
            if limits.respect_robots:
                robots_ok = self._robots.allowed(url)
                if not robots_ok:
                    continue
            try:
                status, ctype, body = self._fetch(url)
            except Exception:
                continue
            if status != 200 or not body:
                continue
            raw = body
            content_bytes = len(raw.encode("utf-8", errors="replace"))
            if content_bytes > limits.max_bytes:
                # Truncate by characters approximately.
                raw = raw[: limits.max_bytes]
                content_bytes = limits.max_bytes
            title = extract_title(raw, fallback=url)
            text = html_to_text(raw, max_chars=min(12_000, limits.max_bytes))
            if not text:
                continue
            pages.append(
                CrawlPage(
                    uri=url,
                    title=title,
                    excerpt=text[:1200],
                    depth=depth,
                    from_uri=parent,
                    robots_allowed=robots_ok,
                    content_bytes=content_bytes,
                )
            )
            if depth >= limits.max_depth:
                continue
            if "html" not in (ctype or "") and "<html" not in raw[:200].lower():
                continue
            for link in extract_links(raw, base=url, limit=limits.max_links_per_page):
                if link in seen:
                    continue
                if not self._host_ok(link, seed_host=seed_host or host_of(url)):
                    continue
                if limits.respect_robots and not self._robots.allowed(link):
                    continue
                queue.append((link, depth + 1, url))
                if len(pages) + len(queue) >= limits.max_pages * 3:
                    # Bound frontier growth.
                    break
        return pages
