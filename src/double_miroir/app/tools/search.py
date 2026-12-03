"""Cited search — read tool returning Source / SourceSpan evidence."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.domain.entities import Source, SourceKind, SourceSpan
from double_miroir.domain.permissions import assert_untrusted_payload


# Tiny in-process corpus for demos / tests (not a real web search).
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
    # Fallback: first overlapping token
    for token in q.split():
        idx = lower.find(token)
        if idx >= 0:
            end = min(len(text), idx + max(80, len(token)))
            return idx, end
    return None


class CitedSearchTool:
    """Read-only cited search over a local corpus (stub for deep research later)."""

    def __init__(
        self,
        evidence: EvidenceRegister,
        *,
        corpus: list[dict[str, str]] | None = None,
    ) -> None:
        self.evidence = evidence
        self.corpus = corpus if corpus is not None else list(DEFAULT_CORPUS)

    def search(
        self,
        query: str,
        *,
        run_id: UUID | None = None,
        profile_id: UUID | None = None,
        project_id: UUID | None = None,
        limit: int = 5,
    ) -> dict[str, Any]:
        assert_untrusted_payload({"query": query}, source="search_input")
        hits: list[dict[str, Any]] = []
        for doc in self.corpus:
            offsets = _find_match(doc["text"], query)
            if offsets is None and query.lower() not in doc["title"].lower():
                continue
            start, end = offsets if offsets is not None else (0, min(120, len(doc["text"])))
            # Expand to a readable window around the match.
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
                metadata={"query": query},
            )
            span = SourceSpan(
                source_id=source.id,
                start=window_start,
                end=window_end,
                text=excerpt,
                locator=f"chars:{window_start}-{window_end}",
            )
            # Consulted only — no claim yet. Affirmations require evidence.cite().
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
                }
            )
            if len(hits) >= limit:
                break

        # Consulted sources ≠ claims. Hits are retrieval receipts; claims only
        # exist once evidence.cite() creates a citation against a span.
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
        claims: list[dict[str, Any]] = []
        # Observation is always untrusted — even empty results.
        return {
            "ok": True,
            "untrusted": True,
            "tool": "search.cited",
            "query": query,
            "hits": hits,
            "hit_count": len(hits),
            "consulted": consulted,
            "claims": claims,
            "distinction": {
                "consulted": "sources/spans actually retrieved",
                "claims": "affirmations bound to a citation (evidence.cite)",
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
            )

        return handler
