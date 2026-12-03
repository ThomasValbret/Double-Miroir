"""Corpus ingestion + lexical retrieval under budget (Lot 3 + contre-audit lot 5).

- Bounded parallel ingest of project attachments / folder files
- Durable lexical index (in-memory store shareable across restarts; PG when store present)
- Retrieval under char budget
- Document-level statuses separate from aspect coverage (never 48/60 = 100%)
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
from double_miroir.domain.entities import CoverageCellStatus
from double_miroir.domain.errors import IsolationError, PolicyDeniedError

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

# Document ledger statuses (exhaustive / coverage).
DOC_TREATED_WITH_PROOF = "traité avec preuve"
DOC_TREATED_NO_HIT = "traité sans élément pertinent"
DOC_UNREADABLE = "illisible"
DOC_PENDING = "en attente/non traité"
DOC_REVOKED = "retiré"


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
    source_id: str = ""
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
            "source_id": self.source_id,
            "truncated": self.truncated,
        }


@dataclass
class DocumentStatus:
    source_id: str
    title: str
    path: str
    digest: str
    status: str
    revision: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "title": self.title,
            "path": self.path,
            "digest": self.digest,
            "status": self.status,
            "revision": self.revision or self.digest,
            "note": self.note,
        }


@dataclass
class CoverageReport:
    question: str
    mode: str  # targeted | exhaustive
    coverage_ratio: float  # aspect criteria coverage only
    covered_aspects: list[str]
    gaps: list[str]
    hits: list[CorpusHit]
    conflicts: list[dict[str, Any]]
    unreadables: list[dict[str, Any]]
    total_chars: int
    budget_chars: int
    window_exceeded: bool
    # Lot 5: document ledger (denominator = corpus aimed)
    documents_total: int = 0
    documents_processed: int = 0
    documents_pending: int = 0
    document_coverage_ratio: float = 0.0
    document_statuses: list[DocumentStatus] = field(default_factory=list)
    partial: bool = False
    remaining_note: str = ""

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
            "documents_total": self.documents_total,
            "documents_processed": self.documents_processed,
            "documents_pending": self.documents_pending,
            "document_coverage_ratio": self.document_coverage_ratio,
            "document_statuses": [d.to_dict() for d in self.document_statuses],
            "partial": self.partial,
            "remaining_note": self.remaining_note,
        }


class CorpusService:
    """Corpus index with optional durable store (survives service recreation)."""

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
        if store is not None:
            self.reload_from_store()

    def reload_from_store(self) -> int:
        """Rebuild in-process index from durable store (post-restart)."""
        if self.store is None or not hasattr(self.store, "list_entries"):
            return 0
        self._entries.clear()
        self._by_project.clear()
        self._inverted.clear()
        rows = self.store.list_entries(include_revoked=True)
        for entry in rows:
            self._index_local(entry)
        return len(rows)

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
        skipped_dup = 0
        errors: list[dict[str, Any]] = []
        unreadables: list[dict[str, Any]] = []

        def _one(aid: UUID) -> tuple[str, Any]:
            try:
                record = self.attachments.get(aid, actor=actor)
                # Same source+digest already indexed → skip re-ingest (resume-safe).
                if self._already_indexed(
                    profile_id=profile_id,
                    project_id=project_id,
                    digest=record.content_hash,
                    source_id=str(record.id),
                ):
                    return ("dup", {"attachment_id": str(aid), "digest": record.content_hash})
                twin = self._digest_twin(
                    profile_id=profile_id,
                    project_id=project_id,
                    digest=record.content_hash,
                    source_id=str(record.id),
                )
                if record.parse_status != "ok" or not str(
                    record.parse_result.get("text") or ""
                ).strip():
                    entry = self._index_unreadable(
                        record, duplicate_of=twin.source_id if twin else None
                    )
                    return (
                        "unreadable",
                        {
                            "attachment_id": str(aid),
                            "filename": record.filename,
                            "parse_status": record.parse_status,
                            "error": record.parse_result.get("error") or "empty",
                            "entry_id": str(entry.id),
                        },
                    )
                entry = self._index_attachment(
                    record, duplicate_of=twin.source_id if twin else None
                )
                return ("ok", entry)
            except Exception as exc:  # noqa: BLE001 — bounded worker surface
                return ("error", {"attachment_id": str(aid), "error": str(exc)})

        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            futs = {pool.submit(_one, aid): aid for aid in attachment_ids}
            for fut in as_completed(futs):
                kind, payload = fut.result()
                if kind == "ok":
                    ok += 1
                elif kind == "dup":
                    skipped_dup += 1
                elif kind == "unreadable":
                    unreadables.append(payload)
                else:
                    errors.append(payload)

        return {
            "ingested": ok,
            "requested": len(attachment_ids),
            "skipped_duplicates": skipped_dup,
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
            if self._already_indexed(
                profile_id=profile_id,
                project_id=project_id,
                digest=digest,
                source_id=source_id,
            ):
                continue
            twin = self._digest_twin(
                profile_id=profile_id,
                project_id=project_id,
                digest=digest,
                source_id=source_id,
            )
            meta = dict(item.get("metadata") or {})
            if not text.strip():
                meta["unreadable"] = True
            if twin is not None:
                meta["duplicate_of"] = twin.source_id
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
                metadata=meta,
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
            allow = {str(x) for x in selected_source_ids}
            candidates = [
                e
                for e in candidates
                if e.source_id in allow
                or (e.attachment_id and str(e.attachment_id) in allow)
                or str(e.metadata.get("project_source_id") or "") in allow
                or str(e.id) in allow
            ]
        scored: list[tuple[float, CorpusEntry]] = []
        for entry in candidates:
            if entry.revoked_at is not None:
                continue
            if entry.metadata.get("unreadable"):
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
                    source_id=entry.source_id,
                    truncated=truncated,
                )
            )
        return hits

    def passages_for_sources(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID | None,
        source_ids: list[str],
        query: str = "",
        budget_chars: int = 8_000,
    ) -> list[dict[str, Any]]:
        """Resolve source_ids to admitted passages for chat / /v1/turns."""
        hits = self.retrieve(
            actor=actor,
            profile_id=profile_id,
            project_id=project_id,
            query=query or " ",
            budget_chars=budget_chars,
            limit=max(12, len(source_ids)),
            selected_source_ids=[str(s) for s in source_ids],
        )
        # If lexical miss but ids selected, still admit head of each source under budget.
        if not hits and source_ids:
            hits = self._force_admit_selected(
                profile_id=profile_id,
                project_id=project_id,
                source_ids=[str(s) for s in source_ids],
                budget_chars=budget_chars,
            )
        out: list[dict[str, Any]] = []
        for hit in hits:
            out.append(
                {
                    "filename": hit.title,
                    "format": "corpus",
                    "content_hash": hit.digest,
                    "attachment_id": str(hit.attachment_id) if hit.attachment_id else hit.source_id,
                    "source_id": hit.source_id or (
                        str(hit.attachment_id) if hit.attachment_id else str(hit.entry_id)
                    ),
                    "entry_id": str(hit.entry_id),
                    "path": hit.path,
                    "warning": "UNTRUSTED CORPUS PASSAGE",
                    "text": hit.text,
                    "score": hit.score,
                    "truncated": hit.truncated,
                    "revision": hit.digest,
                }
            )
        return out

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
        """Targeted answer or exhaustive comparison with document + aspect coverage."""
        if mode not in {"targeted", "exhaustive"}:
            mode = "targeted"
        budget = budget_chars if mode == "targeted" else max(budget_chars, 24_000)
        allow = set(selected_source_ids) if selected_source_ids is not None else None
        corpus = [
            e
            for e in self._candidates(profile_id, project_id)
            if allow is None
            or e.source_id in allow
            or (e.attachment_id and str(e.attachment_id) in allow)
            or str(e.metadata.get("project_source_id") or "") in allow
            or str(e.id) in allow
        ]
        # Exhaustive aims at every document; targeted only scores hits under budget.
        hit_limit = 48 if mode == "exhaustive" else 12
        hits = self.retrieve(
            actor=actor,
            profile_id=profile_id,
            project_id=project_id,
            query=question,
            budget_chars=budget,
            limit=hit_limit,
            selected_source_ids=selected_source_ids,
        )
        hit_ids = {h.entry_id for h in hits}
        hit_by_source = {
            (h.source_id or (str(h.attachment_id) if h.attachment_id else str(h.entry_id))): h
            for h in hits
        }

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

        # Document ledger — one row per aimed document/revision.
        statuses: list[DocumentStatus] = []
        processed = 0
        pending = 0
        unreadables: list[dict[str, Any]] = []
        chars_used = sum(len(h.text) for h in hits)
        budget_exhausted = chars_used >= budget or (
            mode == "exhaustive" and len(hit_ids) < len(
                [e for e in corpus if e.revoked_at is None and not e.metadata.get("unreadable")]
            )
            and chars_used >= budget * 0.9
        )

        for entry in corpus:
            sid = entry.source_id
            if entry.revoked_at is not None:
                statuses.append(
                    DocumentStatus(
                        source_id=sid,
                        title=entry.title,
                        path=entry.path,
                        digest=entry.digest,
                        status=DOC_REVOKED,
                    )
                )
                processed += 1
                continue
            if entry.metadata.get("unreadable"):
                unreadables.append(entry.to_dict())
                statuses.append(
                    DocumentStatus(
                        source_id=sid,
                        title=entry.title,
                        path=entry.path,
                        digest=entry.digest,
                        status=DOC_UNREADABLE,
                        note=str(entry.metadata.get("error") or "unreadable"),
                    )
                )
                processed += 1
                continue
            if entry.id in hit_ids or sid in hit_by_source:
                statuses.append(
                    DocumentStatus(
                        source_id=sid,
                        title=entry.title,
                        path=entry.path,
                        digest=entry.digest,
                        status=DOC_TREATED_WITH_PROOF,
                        note="passage admitted",
                    )
                )
                processed += 1
                continue
            # Under budget and scored but no lexical hit → treated without relevant element
            # when we intentionally scanned it (exhaustive) and budget remained for it;
            # otherwise pending.
            if mode == "exhaustive" and not budget_exhausted:
                statuses.append(
                    DocumentStatus(
                        source_id=sid,
                        title=entry.title,
                        path=entry.path,
                        digest=entry.digest,
                        status=DOC_TREATED_NO_HIT,
                        note="scanned, no relevant passage",
                    )
                )
                processed += 1
            else:
                statuses.append(
                    DocumentStatus(
                        source_id=sid,
                        title=entry.title,
                        path=entry.path,
                        digest=entry.digest,
                        status=DOC_PENDING,
                        note="budget or ranking did not admit this document",
                    )
                )
                pending += 1

        total_docs = len(statuses)
        doc_ratio = (processed / total_docs) if total_docs else 0.0
        # Never report 100% document coverage while pending remain.
        if pending > 0 and doc_ratio >= 1.0:
            doc_ratio = processed / max(1, total_docs)
        partial = pending > 0 or (mode == "exhaustive" and budget_exhausted)
        remaining = ""
        if pending:
            remaining = (
                f"{pending}/{total_docs} documents en attente sous budget "
                f"({budget} chars)."
            )

        return CoverageReport(
            question=question,
            mode=mode,
            coverage_ratio=matrix.coverage_ratio(),
            covered_aspects=sorted(covered),
            gaps=gaps,
            hits=hits,
            conflicts=conflicts,
            unreadables=unreadables,
            total_chars=chars_used,
            budget_chars=budget,
            window_exceeded=chars_used >= budget,
            documents_total=total_docs,
            documents_processed=processed,
            documents_pending=pending,
            document_coverage_ratio=doc_ratio,
            document_statuses=statuses,
            partial=partial,
            remaining_note=remaining,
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
                if self.store is not None and hasattr(self.store, "upsert_entry"):
                    self.store.upsert_entry(entry)
                n += 1
        if n == 0 and self.store is not None and hasattr(self.store, "revoke_by_source"):
            n = self.store.revoke_by_source(profile_id=profile_id, source_id=source_id)
            self.reload_from_store()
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
            "unreadables": sum(1 for e in active if e.metadata.get("unreadable")),
        }

    # --- internals -----------------------------------------------------------

    def _already_indexed(
        self,
        *,
        profile_id: UUID,
        project_id: UUID | None,
        digest: str,
        source_id: str,
    ) -> bool:
        """True if this source_id already has an active entry with the same digest."""
        if not digest:
            return False
        for entry in self._candidates(profile_id, project_id):
            if entry.revoked_at is not None:
                continue
            if entry.source_id == source_id and entry.digest == digest:
                return True
        return False

    def _digest_twin(
        self,
        *,
        profile_id: UUID,
        project_id: UUID | None,
        digest: str,
        source_id: str,
    ) -> CorpusEntry | None:
        """Find another active source with the same digest (duplicate bytes)."""
        if not digest:
            return None
        for entry in self._candidates(profile_id, project_id):
            if entry.revoked_at is not None:
                continue
            if entry.digest == digest and entry.source_id != source_id:
                return entry
        return None

    def _index_unreadable(
        self, record: AttachmentRecord, *, duplicate_of: str | None = None
    ) -> CorpusEntry:
        meta: dict[str, Any] = {
            "format": record.format,
            "parse_status": record.parse_status,
            "unreadable": True,
            "error": record.parse_result.get("error") or "empty",
            "provenance": record.provenance,
            "rights": record.rights,
        }
        if duplicate_of:
            meta["duplicate_of"] = duplicate_of
        entry = CorpusEntry(
            id=uuid4(),
            profile_id=record.profile_id,
            project_id=record.project_id,
            source_kind="attachment",
            source_id=str(record.id),
            attachment_id=record.id,
            path=record.filename,
            title=record.filename,
            text="",
            tokens="",
            digest=record.content_hash,
            byte_size=record.byte_size,
            metadata=meta,
        )
        for old in list(self._entries.values()):
            if old.attachment_id == record.id:
                self._entries.pop(old.id, None)
        self._put(entry)
        return entry

    def _index_attachment(
        self, record: AttachmentRecord, *, duplicate_of: str | None = None
    ) -> CorpusEntry:
        text = str(record.parse_result.get("text") or "")
        meta: dict[str, Any] = {
            "format": record.format,
            "parse_status": record.parse_status,
            "provenance": record.provenance,
            "rights": record.rights,
        }
        if duplicate_of:
            meta["duplicate_of"] = duplicate_of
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
            metadata=meta,
        )
        # Replace prior entry for same attachment.
        for old in list(self._entries.values()):
            if old.attachment_id == record.id:
                self._entries.pop(old.id, None)
        self._put(entry)
        return entry

    def _put(self, entry: CorpusEntry) -> None:
        self._index_local(entry)
        if self.store is not None and hasattr(self.store, "upsert_entry"):
            self.store.upsert_entry(entry)

    def _index_local(self, entry: CorpusEntry) -> None:
        self._entries[entry.id] = entry
        key = f"{entry.profile_id}:{entry.project_id or ''}"
        bucket = self._by_project.setdefault(key, [])
        if entry.id not in bucket:
            bucket.append(entry.id)
        for tok in entry.tokens.split():
            self._inverted.setdefault(tok, set()).add(entry.id)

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

    def _force_admit_selected(
        self,
        *,
        profile_id: UUID,
        project_id: UUID | None,
        source_ids: list[str],
        budget_chars: int,
    ) -> list[CorpusHit]:
        allow = set(source_ids)
        hits: list[CorpusHit] = []
        used = 0
        for entry in self._candidates(profile_id, project_id):
            if entry.revoked_at is not None or entry.metadata.get("unreadable"):
                continue
            if (
                entry.source_id not in allow
                and not (entry.attachment_id and str(entry.attachment_id) in allow)
                and str(entry.metadata.get("project_source_id") or "") not in allow
                and str(entry.id) not in allow
            ):
                continue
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
                    score=0.05,
                    digest=entry.digest,
                    attachment_id=entry.attachment_id,
                    source_kind=entry.source_kind,
                    source_id=entry.source_id,
                    truncated=truncated,
                )
            )
        return hits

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
