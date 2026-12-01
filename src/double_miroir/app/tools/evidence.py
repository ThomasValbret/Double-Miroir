"""Minimal evidence register — sources, spans, citations.

Citations must reference a SourceSpan that was actually retrieved.
Tool / retrieved content remains labeled untrusted.
"""

from __future__ import annotations

from uuid import UUID

from double_miroir.domain.entities import Citation, EvidenceEntry, Source, SourceSpan
from double_miroir.domain.errors import NotFoundError, UntrustedContentError
from double_miroir.domain.permissions import assert_untrusted_payload


class EvidenceRegister:
    """In-memory proof ledger for retrieved spans and citations."""

    def __init__(self) -> None:
        self._sources: dict[UUID, Source] = {}
        self._spans: dict[UUID, SourceSpan] = {}
        self._citations: dict[UUID, Citation] = {}
        self._entries: list[EvidenceEntry] = []

    def add_source(self, source: Source) -> Source:
        assert_untrusted_payload(
            {"uri": source.uri, "title": source.title, **source.metadata},
            source="evidence",
        )
        if not source.untrusted:
            raise UntrustedContentError("Evidence sources must stay untrusted")
        self._sources[source.id] = source
        return source

    def add_span(self, span: SourceSpan) -> SourceSpan:
        if span.source_id not in self._sources:
            raise NotFoundError(f"Unknown source {span.source_id}")
        if span.start < 0 or span.end < span.start:
            raise UntrustedContentError("Invalid source span offsets")
        self._spans[span.id] = span
        return span

    def record(
        self,
        *,
        source: Source,
        span: SourceSpan,
        run_id: UUID | None = None,
        tool_name: str = "",
        claim: str = "",
    ) -> EvidenceEntry:
        self.add_source(source)
        if span.source_id != source.id:
            raise UntrustedContentError("Span source_id must match source")
        self.add_span(span)
        citation_id = None
        if claim:
            citation = Citation(source_id=source.id, span_id=span.id, claim=claim)
            self._citations[citation.id] = citation
            citation_id = citation.id
        entry = EvidenceEntry(
            run_id=run_id,
            source_id=source.id,
            span_id=span.id,
            citation_id=citation_id,
            tool_name=tool_name,
            untrusted=True,
        )
        self._entries.append(entry)
        return entry

    def cite(self, *, span_id: UUID, claim: str) -> Citation:
        """Create a citation only if the span was retrieved into this register."""
        span = self._spans.get(span_id)
        if span is None:
            raise NotFoundError(f"Cannot cite unknown span {span_id}")
        citation = Citation(source_id=span.source_id, span_id=span.id, claim=claim)
        self._citations[citation.id] = citation
        return citation

    def get_source(self, source_id: UUID) -> Source:
        try:
            return self._sources[source_id]
        except KeyError as exc:
            raise NotFoundError(f"Unknown source {source_id}") from exc

    def get_span(self, span_id: UUID) -> SourceSpan:
        try:
            return self._spans[span_id]
        except KeyError as exc:
            raise NotFoundError(f"Unknown span {span_id}") from exc

    def get_citation(self, citation_id: UUID) -> Citation:
        try:
            return self._citations[citation_id]
        except KeyError as exc:
            raise NotFoundError(f"Unknown citation {citation_id}") from exc

    def list_entries(self, *, run_id: UUID | None = None) -> list[EvidenceEntry]:
        if run_id is None:
            return list(self._entries)
        return [e for e in self._entries if e.run_id == run_id]

    def list_spans_for_source(self, source_id: UUID) -> list[SourceSpan]:
        return [s for s in self._spans.values() if s.source_id == source_id]
