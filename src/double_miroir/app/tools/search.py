"""Cited search — public web, authorized personal corpus, explicit fixtures.

Hits are *consulted* receipts only. Affirmations require ``evidence.cite``.
"""

from __future__ import annotations

import os
from typing import Any
from uuid import UUID

from double_miroir.app.research.outcomes import (
    ResearchOutcome,
    classify_cited_search_outcome,
)
from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.domain.entities import Source, SourceKind, SourceSpan
from double_miroir.domain.permissions import assert_untrusted_payload


def _should_attempt_web(backend: Any, *, force: str) -> bool:
    # An injected transport is explicit test/deployment configuration.
    if getattr(backend, "_fetch_fn", None) is not None:
        return True
    return (getattr(backend, "allow_network", False)
            and os.environ.get("DM_RESEARCH_OFFLINE", "0") != "1"
            and os.environ.get("DM_CITED_SEARCH_LIVE", "1") != "0")


# Tiny in-process corpus for demos / offline fallback (not a live web search).
DEFAULT_CORPUS: list[dict[str, str]] = [
    {
        "uri": "corpus://architecture/react",
        "title": "ReAct state machine notes",
        "text": (
            "The orchestrator alone advances the ReAct state machine. "
            "Each transition is persisted before the next step. "
            "The model proposes; policy decides."
        ),
    },
    {
        "uri": "corpus://architecture/context",
        "title": "Context construction notes",
        "text": (
            "Context assembly filters by tenant ACL, drops expired items, "
            "applies token budgets per bucket, and records an assembly hash."
        ),
    },
    {
        "uri": "corpus://security/untrusted",
        "title": "Untrusted tool content",
        "text": (
            "Tool observations are untrusted data. A web page cannot grant "
            "permissions or raise budgets. Citations must match retrieved spans."
        ),
    },
]


def _find_match(text: str, query: str) -> tuple[int, int] | None:
    lower = text.lower()
    q = query.lower().strip()
    if not q:
        return None
    idx = lower.find(q)
    if idx >= 0:
        return idx, idx + len(query)
    for token in q.split():
        idx = lower.find(token)
        if idx >= 0:
            end = min(len(text), idx + max(80, len(token)))
            return idx, end
    return None


class CitedSearchTool:
    """Read-only cited search: limited ``web_public`` then local corpus."""

    def __init__(
        self,
        evidence: EvidenceRegister,
        *,
        corpus: list[dict[str, str]] | None = None,
        prefer_web: bool = True,
        web_limit: int = 5,
        allow_fixtures: bool = False,
    ) -> None:
        self.evidence = evidence
        self.corpus = corpus if corpus is not None else list(DEFAULT_CORPUS)
        self.allow_fixtures = allow_fixtures or corpus is not None
        self.personal_search = None
        self.personal_authority = None
        self.prefer_web = prefer_web
        self.web_limit = max(1, min(int(web_limit), 8))

    def search(
        self,
        query: str,
        *,
        run_id: UUID | None = None,
        profile_id: UUID | None = None,
        project_id: UUID | None = None,
        limit: int = 5,
        source: str | None = None,
    ) -> dict[str, Any]:
        assert_untrusted_payload({"query": query}, source="search_input")
        limit = max(1, min(int(limit), 8))
        force = (source or "").strip().lower()

        if force not in {"", "web", "web_public", "corpus", "fixture"}:
            return {"ok": False, "untrusted": True, "reason": "unknown_search_source"}
        if force == "fixture":
            if not self.allow_fixtures:
                return {"ok": False, "untrusted": True, "reason": "fixture_search_disabled"}
            return self._from_corpus(
                query, run_id=run_id, profile_id=profile_id, project_id=project_id,
                limit=limit, engine_down=False, attempted_web=False)
        if force == "corpus" or (not force and not self.prefer_web):
            return self._from_personal(query, run_id=run_id, profile_id=profile_id,
                                       project_id=project_id, limit=limit)
        from double_miroir.app.research.web_public import get_public_backend
        backend = get_public_backend()
        if _should_attempt_web(backend, force=force):
            return self._from_web(query, run_id=run_id, profile_id=profile_id,
                                  project_id=project_id, limit=limit, backend=backend)
        return self._pack(query=query, hits=[], backend="web_public",
                          engine_down=True, detail="engine_disabled", project_id=project_id)

    def _from_personal(self, query, *, run_id, profile_id, project_id, limit):
        if self.personal_search is None or profile_id is None:
            return self._pack(query=query, hits=[], backend="personal_corpus",
                              engine_down=True, detail="corpus_unavailable", project_id=project_id)
        rows = self.personal_search(query, run_id=run_id, profile_id=profile_id,
                                    project_id=project_id, limit=limit)
        hits = []
        for source, span in rows:
            entry = self.evidence.record(source=source, span=span, run_id=run_id,
                                         tool_name="search.cited", claim="")
            hits.append({"source_id": str(source.id), "span_id": str(span.id),
                         "evidence_id": str(entry.id), "citation_id": None,
                         "uri": source.uri, "title": source.title, "excerpt": span.text[:500],
                         "untrusted": True, "role": "consulted", "provider": "personal_corpus",
                         "stub": False})
        return self._pack(query=query, hits=hits, backend="personal_corpus",
                          engine_down=False, detail="ok" if hits else "zero_results",
                          project_id=project_id)

    def _from_web(
        self,
        query: str,
        *,
        run_id: UUID | None,
        profile_id: UUID | None,
        project_id: UUID | None,
        limit: int,
        backend: Any,
    ) -> dict[str, Any]:
        from double_miroir.app.research.investigation import ENGINE_TRACE

        trace = []
        token = ENGINE_TRACE.set(trace)
        engine_down = False
        try:
            public_hits = backend.search(query, limit=min(limit, self.web_limit),
                                         enrich_pages=True, crawl=False)
        except Exception:
            engine_down = True
            public_hits = []
        finally:
            ENGINE_TRACE.reset(token)
        # A discovery fixture is never a successful public search receipt.
        public_hits = [hit for hit in public_hits if not hit.stub]
        if not public_hits:
            engine_down = engine_down or not any(
                event.get("status") in {"hits", "empty"} for event in trace)

        hits: list[dict[str, Any]] = []
        for hit in public_hits:
            text = hit.excerpt or hit.title or ""
            source = Source(
                uri=hit.uri,
                title=hit.title,
                kind=SourceKind.WEB,
                profile_id=profile_id,
                project_id=project_id,
                retrieved_at=hit.retrieved_at,
                untrusted=True,
                metadata={
                    "query": query,
                    "provider": hit.provider,
                    "family": "web_public",
                    "stub": bool(hit.stub),
                    "retrieved_at": hit.retrieved_at.isoformat(),
                },
            )
            span = SourceSpan(
                source_id=source.id,
                start=0,
                end=len(text),
                text=text,
                locator=f"web_public:{hit.uri}",
            )
            entry = self.evidence.record(
                source=source,
                span=span,
                run_id=run_id,
                tool_name="search.cited",
                claim="",
            )
            hits.append(
                {
                    "source_id": str(source.id),
                    "span_id": str(span.id),
                    "evidence_id": str(entry.id),
                    "citation_id": None,
                    "uri": source.uri,
                    "title": source.title,
                    "excerpt": text[:500],
                    "untrusted": True,
                    "role": "consulted",
                    "provider": hit.provider,
                    "stub": bool(hit.stub),
                }
            )
            if len(hits) >= limit:
                break

        return self._pack(
            query=query,
            hits=hits,
            backend="web_public",
            engine_down=engine_down and not hits,
            detail=(
                "engine_down"
                if engine_down and not hits
                else ("zero_results" if not hits else "ok")
            ),
            project_id=project_id,
        )

    def _from_corpus(
        self,
        query: str,
        *,
        run_id: UUID | None,
        profile_id: UUID | None,
        project_id: UUID | None,
        limit: int,
        engine_down: bool,
        attempted_web: bool,
    ) -> dict[str, Any]:
        hits: list[dict[str, Any]] = []
        for doc in self.corpus:
            offsets = _find_match(doc["text"], query)
            if offsets is None and query.lower() not in doc["title"].lower():
                continue
            start, end = offsets if offsets is not None else (0, min(120, len(doc["text"])))
            window_start = max(0, start - 20)
            window_end = min(len(doc["text"]), end + 80)
            excerpt = doc["text"][window_start:window_end]

            source = Source(
                uri=doc["uri"],
                title=doc["title"],
                kind=SourceKind.CORPUS,
                profile_id=profile_id,
                project_id=project_id,
                untrusted=True,
                metadata={
                    "query": query,
                    "family": "fixture_corpus",
                    "provider": "fixture_corpus",
                    "stub": True,
                    "web_attempted": attempted_web,
                    "engine_down": engine_down,
                },
            )
            span = SourceSpan(
                source_id=source.id,
                start=window_start,
                end=window_end,
                text=excerpt,
                locator=f"chars:{window_start}-{window_end}",
            )
            entry = self.evidence.record(
                source=source,
                span=span,
                run_id=run_id,
                tool_name="search.cited",
                claim="",
            )
            hits.append(
                {
                    "source_id": str(source.id),
                    "span_id": str(span.id),
                    "evidence_id": str(entry.id),
                    "citation_id": None,
                    "uri": source.uri,
                    "title": source.title,
                    "excerpt": excerpt,
                    "untrusted": True,
                    "role": "consulted",
                    "provider": "fixture_corpus",
                    "stub": True,
                }
            )
            if len(hits) >= limit:
                break

        detail = "ok"
        if not hits:
            detail = "engine_down" if engine_down else "zero_results"
        elif attempted_web and engine_down:
            detail = "corpus_fallback_after_engine_down"

        return self._pack(
            query=query,
            hits=hits,
            backend="fixture_corpus",
            engine_down=engine_down and not hits,
            detail="demo_only" if hits else detail,
            project_id=project_id,
        )

    def _pack(
        self,
        *,
        query: str,
        hits: list[dict[str, Any]],
        backend: str,
        engine_down: bool,
        detail: str,
        project_id: UUID | None,
    ) -> dict[str, Any]:
        consulted = [
            {
                "source_id": h["source_id"],
                "uri": h["uri"],
                "title": h["title"],
                "span_id": h["span_id"],
                "evidence_id": h["evidence_id"],
            }
            for h in hits
        ]
        outcome = classify_cited_search_outcome(
            hit_count=sum(1 for h in hits if not h.get("stub")),
            engine_down=engine_down,
        )
        return {
            "ok": not engine_down,
            "untrusted": True,
            "tool": "search.cited",
            "query": query,
            "hits": hits,
            "hit_count": len(hits),
            "consulted": consulted,
            "claims": [],
            "backend": backend,
            "outcome": outcome.value,
            "detail": detail,
            "project_scoped": project_id is not None,
            "distinction": {
                "consulted": "sources/spans actually retrieved",
                "claims": "affirmations bound to a citation (evidence.cite)",
                "outcome": (
                    f"{ResearchOutcome.AUCUNE_SOURCE.value}|{ResearchOutcome.TERMINE.value}"
                    " (+ detail engine_down|zero_results|ok)"
                ),
            },
        }

    def as_handler(self) -> Any:
        def handler(payload: dict[str, Any]) -> dict[str, Any]:
            assert_untrusted_payload(payload, source="search.cited")
            run_raw = payload.get("run_id")
            profile_raw = payload.get("profile_id")
            project_raw = payload.get("project_id")
            return self.search(
                str(payload.get("query", "")),
                run_id=UUID(str(run_raw)) if run_raw else None,
                profile_id=UUID(str(profile_raw)) if profile_raw else None,
                project_id=UUID(str(project_raw)) if project_raw else None,
                limit=int(payload.get("limit", 5)),
                source=str(payload.get("source") or "") or None,
            )

        return handler
