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

    def add_span(
        self,
        span: SourceSpan | None = None,
        *,
        source_id: UUID | None = None,
        start: int | None = None,
        end: int | None = None,
        text: str | None = None,
        page: int | None = None,
        locator: str = "",
    ) -> SourceSpan:
        if span is None:
            if source_id is None or start is None or end is None or text is None:
                raise UntrustedContentError("add_span requires a SourceSpan or field kwargs")
            span = SourceSpan(
                source_id=source_id,
                start=start,
                end=end,
                text=text,
                page=page,
                locator=locator,
            )
        if span.source_id not in self._sources:
            raise NotFoundError(f"Unknown source {span.source_id}")
        if span.start < 0 or span.end < span.start:
            raise UntrustedContentError("Invalid source span offsets")
        self._spans[span.id] = span
        return span

    def list_sources(self) -> list[Source]:
        return list(self._sources.values())

    def upsert_source(self, source: Source) -> Source:
        if source.id not in self._sources:
            return self.add_source(source)
        if not source.untrusted:
            raise UntrustedContentError("Evidence sources must stay untrusted")
        self._sources[source.id] = source
        return source

    def remove_source(self, source_id: UUID) -> None:
        if source_id not in self._sources:
            raise NotFoundError(f"Unknown source {source_id}")
        del self._sources[source_id]
        span_ids = [sid for sid, sp in self._spans.items() if sp.source_id == source_id]
        for sid in span_ids:
            del self._spans[sid]
        cite_ids = [
            cid
            for cid, c in self._citations.items()
            if c.source_id == source_id or c.span_id in span_ids
        ]
        for cid in cite_ids:
            del self._citations[cid]
        self._entries = [
            e
            for e in self._entries
            if e.source_id != source_id and e.span_id not in span_ids
        ]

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

    def render_markdown_citations(
        self, *, run_id: UUID | None = None, limit: int = 32
    ) -> str:
        """Render retrieved citations as Markdown footnotes linked to spans."""
        lines: list[str] = []
        seen: set[UUID] = set()
        entries = self.list_entries(run_id=run_id)
        n = 0
        for entry in entries:
            if entry.citation_id is None or entry.citation_id in seen:
                continue
            seen.add(entry.citation_id)
            try:
                citation = self.get_citation(entry.citation_id)
                source = self.get_source(citation.source_id)
                span = self.get_span(citation.span_id)
            except NotFoundError:
                continue
            n += 1
            locator = span.locator or str(span.id)
            claim = (citation.claim or span.text[:120]).strip()
            excerpt = span.text.strip().replace("\n", " ")
            if len(excerpt) > 200:
                excerpt = excerpt[:197] + "…"
            lines.append(
                f"[^{n}]: **{source.title or source.uri}** — {claim}\n"
                f"    `{locator}` · « {excerpt} »"
            )
            if n >= limit:
                break
        if not lines:
            return ""
        return "## Citations\n\n" + "\n\n".join(lines)

    def list_entries(self, *, run_id: UUID | None = None) -> list[EvidenceEntry]:
        if run_id is None:
            return list(self._entries)
        return [e for e in self._entries if e.run_id == run_id]

    def list_spans_for_source(self, source_id: UUID) -> list[SourceSpan]:
        return [s for s in self._spans.values() if s.source_id == source_id]
