"""Corpus ingestion + lexical retrieval under budget (Lot 3).

- Bounded parallel ingest of project attachments / folder files
- Lexical index (token inverted lists in-process; PG rows when store present)
- Retrieval under char budget
- Coverage / gap report for exhaustive synthesis
"""

from __future__ import annotations

import hashlib
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from double_miroir.app.attachments.service import AttachmentRecord, AttachmentService
from double_miroir.app.research.coverage import empty_matrix, mark_covered, match_aspects
from double_miroir.domain.entities import CoverageCellStatus, CoverageMatrix
from double_miroir.domain.errors import IsolationError, NotFoundError, PolicyDeniedError

_TOKEN_RE = re.compile(r"[A-Za-zÀ-ÿ0-9_]{2,}")
_STOP = frozenset(
    {
        "le",
        "la",
        "les",
        "un",
        "une",
        "des",
        "de",
        "du",
        "et",
        "ou",
        "à",
        "en",
        "pour",
        "avec",
        "sur",
        "dans",
        "the",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "for",
        "a",
        "an",
        "is",
        "are",
        "be",
    }
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def tokenize(text: str) -> list[str]:
    toks = [t.lower() for t in _TOKEN_RE.findall(text or "")]
    return [t for t in toks if t not in _STOP]


@dataclass
class CorpusEntry:
    id: UUID
    profile_id: UUID
    project_id: UUID | None
    source_kind: str
    source_id: str
    attachment_id: UUID | None
    path: str
    title: str
    text: str
    tokens: str
    digest: str
    byte_size: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=_utcnow)
    revoked_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "profile_id": str(self.profile_id),
            "project_id": str(self.project_id) if self.project_id else None,
            "source_kind": self.source_kind,
            "source_id": self.source_id,
            "attachment_id": str(self.attachment_id) if self.attachment_id else None,
            "path": self.path,
            "title": self.title,
            "text": self.text,
            "digest": self.digest,
            "byte_size": self.byte_size,
            "metadata": self.metadata,
            "created_at": self.created_at.isoformat(),
            "revoked_at": self.revoked_at.isoformat() if self.revoked_at else None,
        }


@dataclass
class CorpusHit:
    entry_id: UUID
    title: str
    path: str
    text: str
    score: float
    digest: str
    attachment_id: UUID | None = None
    source_kind: str = "attachment"
    truncated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_id": str(self.entry_id),
            "title": self.title,
            "path": self.path,
            "text": self.text,
            "score": self.score,
            "digest": self.digest,
            "attachment_id": str(self.attachment_id) if self.attachment_id else None,
            "source_kind": self.source_kind,
            "truncated": self.truncated,
        }


@dataclass
class CoverageReport:
    question: str
    mode: str  # targeted | exhaustive
    coverage_ratio: float
    covered_aspects: list[str]
    gaps: list[str]
    hits: list[CorpusHit]
    conflicts: list[dict[str, Any]]
    unreadables: list[dict[str, Any]]
    total_chars: int
    budget_chars: int
    window_exceeded: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "mode": self.mode,
            "coverage_ratio": self.coverage_ratio,
            "covered_aspects": self.covered_aspects,
            "gaps": self.gaps,
            "hits": [h.to_dict() for h in self.hits],
            "conflicts": self.conflicts,
            "unreadables": self.unreadables,
            "total_chars": self.total_chars,
            "budget_chars": self.budget_chars,
            "window_exceeded": self.window_exceeded,
        }


class CorpusService:
    """In-process corpus index with optional PG mirror via store protocol."""

    def __init__(
        self,
        *,
        attachments: AttachmentService | None = None,
        max_workers: int = 4,
        max_files_per_ingest: int = 200,
        store: Any | None = None,
    ) -> None:
        self.attachments = attachments
        self.max_workers = max(1, max_workers)
        self.max_files_per_ingest = max_files_per_ingest
        self.store = store
        self._entries: dict[UUID, CorpusEntry] = {}
        # project_id|profile → entry ids
        self._by_project: dict[str, list[UUID]] = {}
        self._inverted: dict[str, set[UUID]] = {}

    def ingest_attachments(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID | None,
        attachment_ids: list[UUID] | None = None,
    ) -> dict[str, Any]:
        if actor != profile_id:
            raise IsolationError("Corpus ingest ACL: actor must equal profile_id")
        if self.attachments is None:
            raise PolicyDeniedError("Attachment service required for corpus ingest")
        if attachment_ids is None:
            rows = self.attachments.list(
                actor=actor, profile_id=profile_id, project_id=project_id
            )
            attachment_ids = [r.id for r in rows]
        attachment_ids = attachment_ids[: self.max_files_per_ingest]
        ok = 0
        errors: list[dict[str, Any]] = []
        unreadables: list[dict[str, Any]] = []

        def _one(aid: UUID) -> tuple[str, Any]:
            try:
                record = self.attachments.get(aid, actor=actor)
                if record.parse_status != "ok" or not str(
                    record.parse_result.get("text") or ""
                ).strip():
                    return (
                        "unreadable",
                        {
                            "attachment_id": str(aid),
                            "filename": record.filename,
                            "parse_status": record.parse_status,
                            "error": record.parse_result.get("error") or "empty",
                        },
                    )
                entry = self._index_attachment(record)
                return ("ok", entry)
            except Exception as exc:  # noqa: BLE001 — bounded worker surface
                return ("error", {"attachment_id": str(aid), "error": str(exc)})

        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            futs = {pool.submit(_one, aid): aid for aid in attachment_ids}
            for fut in as_completed(futs):
                kind, payload = fut.result()
                if kind == "ok":
                    ok += 1
                elif kind == "unreadable":
                    unreadables.append(payload)
                else:
                    errors.append(payload)

        return {
            "ingested": ok,
            "requested": len(attachment_ids),
            "errors": errors,
            "unreadables": unreadables,
            "parallel_workers": self.max_workers,
        }

    def ingest_texts(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID | None,
        items: list[dict[str, Any]],
        source_kind: str = "file",
    ) -> int:
        """Index raw text payloads (folder connector / remote)."""
        if actor != profile_id:
            raise IsolationError("Corpus ingest ACL: actor must equal profile_id")
        count = 0
        for item in items[: self.max_files_per_ingest]:
            text = str(item.get("text") or "")
            title = str(item.get("title") or item.get("path") or "untitled")
            path = str(item.get("path") or title)
            source_id = str(item.get("source_id") or path)
            digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
            entry = CorpusEntry(
                id=uuid4(),
                profile_id=profile_id,
                project_id=project_id,
                source_kind=source_kind,
                source_id=source_id,
                attachment_id=UUID(str(item["attachment_id"]))
                if item.get("attachment_id")
                else None,
                path=path,
                title=title,
                text=text,
                tokens=" ".join(tokenize(f"{title} {text}")),
                digest=digest,
                byte_size=len(text.encode("utf-8", errors="replace")),
                metadata=dict(item.get("metadata") or {}),
            )
            self._put(entry)
            count += 1
        return count

    def retrieve(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID | None,
        query: str,
        budget_chars: int = 8_000,
        limit: int = 24,
        selected_source_ids: list[str] | None = None,
    ) -> list[CorpusHit]:
        if actor != profile_id:
            raise IsolationError("Corpus retrieve ACL: actor must equal profile_id")
        q_tokens = tokenize(query)
        candidates = self._candidates(profile_id, project_id)
        if selected_source_ids:
            allow = set(selected_source_ids)
            candidates = [
                e
                for e in candidates
                if e.source_id in allow
                or (e.attachment_id and str(e.attachment_id) in allow)
            ]
        scored: list[tuple[float, CorpusEntry]] = []
        for entry in candidates:
            if entry.revoked_at is not None:
                continue
            score = self._score(q_tokens, entry)
            if score <= 0 and q_tokens:
                continue
            if not q_tokens:
                score = 0.1
            scored.append((score, entry))
        scored.sort(key=lambda x: (-x[0], x[1].title))
        hits: list[CorpusHit] = []
        used = 0
        for score, entry in scored[:limit]:
            remaining = max(0, budget_chars - used)
            if remaining <= 0:
                break
            text = entry.text
            truncated = False
            if len(text) > remaining:
                text = text[:remaining]
                truncated = True
            used += len(text)
            hits.append(
                CorpusHit(
                    entry_id=entry.id,
                    title=entry.title,
                    path=entry.path,
                    text=text,
                    score=score,
                    digest=entry.digest,
                    attachment_id=entry.attachment_id,
                    source_kind=entry.source_kind,
                    truncated=truncated,
                )
            )
        return hits

    def synthesize(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID | None,
        question: str,
        mode: str = "targeted",
        budget_chars: int = 8_000,
        selected_source_ids: list[str] | None = None,
    ) -> CoverageReport:
        """Targeted answer or exhaustive comparison with coverage gaps."""
        if mode not in {"targeted", "exhaustive"}:
            mode = "targeted"
        # Exhaustive pulls a larger budget but still hard-capped.
        budget = budget_chars if mode == "targeted" else max(budget_chars, 24_000)
        hits = self.retrieve(
            actor=actor,
            profile_id=profile_id,
            project_id=project_id,
            query=question,
            budget_chars=budget,
            limit=48 if mode == "exhaustive" else 12,
            selected_source_ids=selected_source_ids,
        )
        matrix = empty_matrix(question)
        for hit in hits:
            for aspect in match_aspects(hit.text, matrix.aspects):
                matrix = mark_covered(
                    matrix,
                    aspect_key=aspect.key,
                    source_id=hit.entry_id,
                    span_id=hit.entry_id,
                    status=CoverageCellStatus.COVERED,
                )
        covered = {
            c.aspect_key
            for c in matrix.cells
            if c.status == CoverageCellStatus.COVERED
        }
        required = [a.key for a in matrix.aspects if a.required]
        gaps = [k for k in required if k not in covered]
        conflicts = self._detect_conflicts(hits)
        unreadables = [
            e.to_dict()
            for e in self._candidates(profile_id, project_id)
            if e.metadata.get("unreadable")
        ]
        total_chars = sum(len(h.text) for h in hits)
        return CoverageReport(
            question=question,
            mode=mode,
            coverage_ratio=matrix.coverage_ratio(),
            covered_aspects=sorted(covered),
            gaps=gaps,
            hits=hits,
            conflicts=conflicts,
            unreadables=unreadables,
            total_chars=total_chars,
            budget_chars=budget,
            window_exceeded=total_chars >= budget,
        )

    def revoke_source(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        source_id: str,
    ) -> int:
        if actor != profile_id:
            raise IsolationError("Corpus revoke ACL")
        n = 0
        now = _utcnow()
        for entry in list(self._entries.values()):
            if entry.profile_id != profile_id:
                continue
            if entry.source_id == source_id or (
                entry.attachment_id and str(entry.attachment_id) == source_id
            ):
                entry.revoked_at = now
                self._entries[entry.id] = entry
                n += 1
        return n

    def stats(
        self, *, actor: UUID, profile_id: UUID, project_id: UUID | None
    ) -> dict[str, Any]:
        if actor != profile_id:
            raise IsolationError("Corpus stats ACL")
        rows = self._candidates(profile_id, project_id)
        active = [e for e in rows if e.revoked_at is None]
        return {
            "entries": len(active),
            "revoked": len(rows) - len(active),
            "total_chars": sum(len(e.text) for e in active),
            "digests": len({e.digest for e in active}),
        }

    # --- internals -----------------------------------------------------------

    def _index_attachment(self, record: AttachmentRecord) -> CorpusEntry:
        text = str(record.parse_result.get("text") or "")
        entry = CorpusEntry(
            id=uuid4(),
            profile_id=record.profile_id,
            project_id=record.project_id,
            source_kind="attachment",
            source_id=str(record.id),
            attachment_id=record.id,
            path=record.filename,
            title=record.filename,
            text=text,
            tokens=" ".join(tokenize(f"{record.filename} {text}")),
            digest=record.content_hash,
            byte_size=record.byte_size,
            metadata={
                "format": record.format,
                "parse_status": record.parse_status,
                "provenance": record.provenance,
                "rights": record.rights,
            },
        )
        # Replace prior entry for same attachment.
        for old in list(self._entries.values()):
            if old.attachment_id == record.id:
                self._entries.pop(old.id, None)
        self._put(entry)
        return entry

    def _put(self, entry: CorpusEntry) -> None:
        self._entries[entry.id] = entry
        key = f"{entry.profile_id}:{entry.project_id or ''}"
        bucket = self._by_project.setdefault(key, [])
        if entry.id not in bucket:
            bucket.append(entry.id)
        for tok in entry.tokens.split():
            self._inverted.setdefault(tok, set()).add(entry.id)
        if self.store is not None and hasattr(self.store, "upsert_entry"):
            self.store.upsert_entry(entry)

    def _candidates(
        self, profile_id: UUID, project_id: UUID | None
    ) -> list[CorpusEntry]:
        key = f"{profile_id}:{project_id or ''}"
        ids = list(self._by_project.get(key) or [])
        # Also include project-less entries when querying a project.
        if project_id is not None:
            ids.extend(self._by_project.get(f"{profile_id}:", []) or [])
        out: list[CorpusEntry] = []
        seen: set[UUID] = set()
        for eid in ids:
            if eid in seen:
                continue
            seen.add(eid)
            entry = self._entries.get(eid)
            if entry is None:
                continue
            if entry.profile_id != profile_id:
                continue
            if project_id is not None and entry.project_id not in {None, project_id}:
                continue
            out.append(entry)
        return out

    def _score(self, q_tokens: list[str], entry: CorpusEntry) -> float:
        if not q_tokens:
            return 0.0
        bag = set(entry.tokens.split())
        hits = sum(1 for t in q_tokens if t in bag)
        if hits == 0:
            # substring fallback for short codes / numbers
            lower = entry.text.lower()
            hits = sum(1 for t in q_tokens if t in lower)
        return hits / max(1, len(q_tokens))

    def _detect_conflicts(self, hits: list[CorpusHit]) -> list[dict[str, Any]]:
        """Flag pairs that mention the same token with opposing numeric claims."""
        conflicts: list[dict[str, Any]] = []
        num_re = re.compile(
            r"(?P<key>[A-Za-zÀ-ÿ_]{3,})\s*(?:=|:|est|is|=)\s*(?P<val>-?\d+(?:[.,]\d+)?)",
            re.I,
        )
        claims: dict[str, list[tuple[str, str]]] = {}
        for hit in hits:
            for m in num_re.finditer(hit.text):
                key = m.group("key").lower()
                val = m.group("val").replace(",", ".")
                claims.setdefault(key, []).append((hit.title, val))
        for key, pairs in claims.items():
            values = {v for _, v in pairs}
            if len(values) > 1:
                conflicts.append(
                    {
                        "key": key,
                        "values": sorted(values),
                        "sources": [{"title": t, "value": v} for t, v in pairs],
                    }
                )
        return conflicts
