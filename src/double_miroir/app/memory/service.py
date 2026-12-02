"""Advanced memory service (Tome §4 + §9.5).

Invariants:
- ACL filters (profile / project) are mandatory on every search path.
- Explicit preferences stay distinct from inferred ones.
- Contradictions version or pending-resolve — never silent overwrite.
- Explicit corrections activate the new value and supersede the old (trace kept).
- Subject keys are independent of the stored value when a separator is present.
- Indexation happens on write; search never re-encodes the whole corpus.
- Forgotten / expired / purged rows are excluded from default retrieval and
  removed from the vector index so they cannot reappear.
- Procedural memories are never auto-created from a single success.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Sequence
from uuid import UUID

from double_miroir.domain.entities import (
    MemoryItem,
    MemoryKind,
    MemoryStatus,
    PreferenceOrigin,
)
from double_miroir.domain.errors import IsolationError, NotFoundError, PolicyDeniedError


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class MemoryWriteResult:
    item: MemoryItem
    contradicted: MemoryItem | None = None
    pending_resolution: bool = False
    corrected: bool = False


class MemoryService:
    """Process-local memory store with real profile/project isolation."""

    def __init__(self, *, embeddings: Any | None = None) -> None:
        self._items: dict[UUID, MemoryItem] = {}
        self._embeddings = embeddings  # EmbeddingService | None
        self._index_ops: int = 0  # observability for "no re-encode on search"

    # --- write path ----------------------------------------------------------

    def write(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        kind: MemoryKind,
        content: str,
        project_id: UUID | None = None,
        preference_origin: PreferenceOrigin = PreferenceOrigin.NONE,
        confidence: float = 1.0,
        expires_at: datetime | None = None,
        subject_key: str = "",
        provenance: dict[str, Any] | None = None,
        allow_procedural_auto: bool = False,
        scope: str = "",
        source_message_id: UUID | None = None,
        source_span: str = "",
    ) -> MemoryWriteResult:
        """Controlled write. Policy owns the call — models only propose."""
        if actor != profile_id:
            raise IsolationError("Memory writes require actor == profile_id")
        if kind == MemoryKind.PROCEDURAL and not allow_procedural_auto:
            if provenance and provenance.get("auto_from_success"):
                raise PolicyDeniedError(
                    "Procedural memory cannot be created automatically from a single success"
                )

        subject = subject_key.strip() or self._default_subject(
            kind, content, preference_origin=preference_origin
        )
        active = self._active_for_subject(
            profile_id=profile_id,
            project_id=project_id,
            subject_key=subject,
        )

        explicit = preference_origin == PreferenceOrigin.EXPLICIT
        prov = dict(provenance or {})
        if scope:
            prov.setdefault("scope", scope)
        if source_message_id is not None:
            prov.setdefault("source_message_id", str(source_message_id))
        if source_span:
            prov.setdefault("source_span", source_span)
        prov.setdefault("written_at", _utcnow().isoformat())
        prov.setdefault(
            "origin",
            preference_origin.value if preference_origin != PreferenceOrigin.NONE else "none",
        )

        if active is None:
            item = MemoryItem(
                profile_id=profile_id,
                project_id=project_id,
                kind=kind,
                content=content,
                explicit=explicit,
                preference_origin=preference_origin,
                confidence=confidence,
                expires_at=expires_at,
                subject_key=subject,
                provenance=prov,
            )
            self._items[item.id] = item
            self._index_item(item)
            return MemoryWriteResult(item=item)

        # Same content → idempotent return of active row (no silent mutate).
        if active.content.strip() == content.strip() and active.kind == kind:
            return MemoryWriteResult(item=active)

        # Explicit preference correction: one active value + supersede prior.
        if preference_origin == PreferenceOrigin.EXPLICIT:
            return self._apply_correction(
                actor=actor,
                profile_id=profile_id,
                project_id=project_id,
                kind=kind,
                content=content,
                preference_origin=preference_origin,
                confidence=confidence,
                expires_at=expires_at,
                subject=subject,
                provenance=prov,
                prior=active,
            )

        # Contradiction: version + mark pending — never overwrite in place.
        active.status = MemoryStatus.CONTRADICTED
        self._items[active.id] = active
        item = MemoryItem(
            profile_id=profile_id,
            project_id=project_id,
            kind=kind,
            content=content,
            explicit=explicit,
            preference_origin=preference_origin,
            confidence=confidence,
            expires_at=expires_at,
            version=active.version + 1,
            parent_id=active.id,
            status=MemoryStatus.PENDING_RESOLUTION,
            contradiction_of=active.id,
            subject_key=subject,
            provenance=prov,
        )
        self._items[item.id] = item
        self._index_item(item)
        return MemoryWriteResult(item=item, contradicted=active, pending_resolution=True)

    def correct(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        subject_key: str,
        content: str,
        project_id: UUID | None = None,
        kind: MemoryKind = MemoryKind.SEMANTIC,
        confidence: float = 1.0,
        provenance: dict[str, Any] | None = None,
        source_message_id: UUID | None = None,
        source_span: str = "",
        scope: str = "profile",
    ) -> MemoryWriteResult:
        """Explicit correction: new ACTIVE value; prior ACTIVE → SUPERSEDED (trace kept)."""
        if actor != profile_id:
            raise IsolationError("Memory correct ACL: actor must equal profile_id")
        subject = subject_key.strip()
        if not subject:
            raise PolicyDeniedError("correct() requires a stable subject_key independent of value")
        prior = self._active_for_subject(
            profile_id=profile_id,
            project_id=project_id,
            subject_key=subject,
        )
        prov = dict(provenance or {})
        prov["correction"] = True
        if prior is not None:
            prov["supersedes"] = str(prior.id)
            prov["previous_content"] = prior.content
        return self._apply_correction(
            actor=actor,
            profile_id=profile_id,
            project_id=project_id,
            kind=kind,
            content=content,
            preference_origin=PreferenceOrigin.EXPLICIT,
            confidence=confidence,
            expires_at=None,
            subject=subject,
            provenance={
                **prov,
                **(
                    {"source_message_id": str(source_message_id)}
                    if source_message_id
                    else {}
                ),
                **({"source_span": source_span} if source_span else {}),
                "scope": scope or prov.get("scope") or "profile",
                "written_at": _utcnow().isoformat(),
                "origin": PreferenceOrigin.EXPLICIT.value,
            },
            prior=prior,
        )

    def _apply_correction(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID | None,
        kind: MemoryKind,
        content: str,
        preference_origin: PreferenceOrigin,
        confidence: float,
        expires_at: datetime | None,
        subject: str,
        provenance: dict[str, Any],
        prior: MemoryItem | None,
    ) -> MemoryWriteResult:
        del actor  # ACL already enforced by caller
        if prior is not None and prior.content.strip() == content.strip():
            return MemoryWriteResult(item=prior, corrected=False)

        version = 1
        parent_id = None
        contradicted = None
        if prior is not None:
            prior.status = MemoryStatus.SUPERSEDED
            self._items[prior.id] = prior
            # Superseded rows stay out of hybrid retrieval; drop derived vectors.
            self._deindex_item(prior.id, tenant_id=str(profile_id))
            version = prior.version + 1
            parent_id = prior.id
            contradicted = prior

        item = MemoryItem(
            profile_id=profile_id,
            project_id=project_id,
            kind=kind,
            content=content,
            explicit=True,
            preference_origin=preference_origin,
            confidence=confidence,
            expires_at=expires_at,
            version=version,
            parent_id=parent_id,
            status=MemoryStatus.ACTIVE,
            contradiction_of=parent_id,
            subject_key=subject,
            provenance=dict(provenance),
        )
        self._items[item.id] = item
        self._index_item(item)
        return MemoryWriteResult(
            item=item,
            contradicted=contradicted,
            pending_resolution=False,
            corrected=prior is not None,
        )

    def resolve_contradiction(
        self,
        *,
        actor: UUID,
        winner_id: UUID,
        loser_ids: Sequence[UUID] | None = None,
    ) -> MemoryItem:
        winner = self._require(winner_id, actor=actor)
        losers = list(loser_ids) if loser_ids is not None else []
        if winner.contradiction_of and winner.contradiction_of not in losers:
            losers.append(winner.contradiction_of)
        for lid in losers:
            loser = self._require(lid, actor=actor)
            if loser.subject_key != winner.subject_key:
                raise PolicyDeniedError("Contradiction resolution requires same subject_key")
            loser.status = MemoryStatus.SUPERSEDED
            self._items[loser.id] = loser
            self._deindex_item(loser.id, tenant_id=str(loser.profile_id))
        winner.status = MemoryStatus.ACTIVE
        self._items[winner.id] = winner
        self._index_item(winner)
        return winner

    # --- search / ACL --------------------------------------------------------

    def search(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID | None = None,
        query: str = "",
        kinds: Sequence[MemoryKind] | None = None,
        include_inferred: bool = True,
        include_history: bool = False,
        limit: int = 20,
        hybrid: bool = True,
        embedding_provider: str | None = None,
    ) -> list[MemoryItem]:
        """Hybrid retrieval (lexical + embeddings) with mandatory ACL filters.

        Lexical search is autonomous (no embeddings required). Hybrid search
        uses the existing vector index — it never re-upserts the whole corpus.
        """
        if actor != profile_id:
            raise IsolationError("Memory search ACL: actor must equal profile_id")

        now = _utcnow()
        q = query.strip().lower()
        kind_set = set(kinds) if kinds else None
        candidates: list[MemoryItem] = []
        for item in self._items.values():
            if item.purged:
                continue
            if item.profile_id != profile_id:
                continue
            if item.project_id is not None:
                if project_id is None or item.project_id != project_id:
                    continue
            elif project_id is not None and item.kind == MemoryKind.PROJECT:
                continue

            if not include_history:
                if item.status in {
                    MemoryStatus.FORGOTTEN,
                    MemoryStatus.SUPERSEDED,
                    MemoryStatus.EXPIRED,
                    MemoryStatus.CONTRADICTED,
                }:
                    continue
                if item.status not in {
                    MemoryStatus.ACTIVE,
                    MemoryStatus.PENDING_RESOLUTION,
                }:
                    continue

            if item.expires_at is not None and item.expires_at <= now:
                if item.status == MemoryStatus.ACTIVE:
                    item.status = MemoryStatus.EXPIRED
                    self._items[item.id] = item
                    self._deindex_item(item.id, tenant_id=str(profile_id))
                if not include_history:
                    continue

            if kind_set is not None and item.kind not in kind_set:
                continue
            if (
                not include_inferred
                and item.preference_origin == PreferenceOrigin.INFERRED
            ):
                continue
            candidates.append(item)

        if not q:
            candidates.sort(key=lambda m: m.created_at, reverse=True)
            return candidates[: max(0, limit)]

        # Lexical hits — autonomous, no embedding side effects.
        lexical = [
            m
            for m in candidates
            if q in m.content.lower() or q in m.subject_key.lower()
        ]
        if not hybrid or self._embeddings is None:
            lexical.sort(key=lambda m: m.created_at, reverse=True)
            return lexical[: max(0, limit)]

        # Vector hits from the write-time index only (no re-encode of candidates).
        try:
            vector_hits = self._embeddings.search(
                query,
                tenant_id=str(profile_id),
                provider=embedding_provider,
                limit=max(limit, 8),
            )
        except Exception:
            vector_hits = []

        by_id = {m.id: m for m in candidates}
        ranked: list[tuple[float, MemoryItem]] = []
        seen: set[UUID] = set()
        for m in lexical:
            ranked.append((1.0, m))
            seen.add(m.id)
        for hit in vector_hits:
            try:
                mid = UUID(str(hit["id"]))
            except ValueError:
                continue
            if mid in seen or mid not in by_id:
                continue
            ranked.append((float(hit.get("score") or 0.0), by_id[mid]))
            seen.add(mid)
        ranked.sort(key=lambda x: x[0], reverse=True)
        return [m for _, m in ranked[: max(0, limit)]]

    def get(self, memory_id: UUID, *, actor: UUID) -> MemoryItem:
        return self._require(memory_id, actor=actor)

    def list_active(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID | None = None,
        subject_key: str | None = None,
    ) -> list[MemoryItem]:
        rows = self.search(
            actor=actor,
            profile_id=profile_id,
            project_id=project_id,
            query="",
            limit=10_000,
            hybrid=False,
        )
        if subject_key:
            rows = [r for r in rows if r.subject_key == subject_key]
        return rows

    # --- lifecycle -----------------------------------------------------------

    def expire_due(self, *, now: datetime | None = None) -> list[MemoryItem]:
        stamp = now or _utcnow()
        expired: list[MemoryItem] = []
        for item in self._items.values():
            if item.purged or item.status == MemoryStatus.FORGOTTEN:
                continue
            if item.expires_at is not None and item.expires_at <= stamp:
                if item.status != MemoryStatus.EXPIRED:
                    item.status = MemoryStatus.EXPIRED
                    self._items[item.id] = item
                    self._deindex_item(item.id, tenant_id=str(item.profile_id))
                    expired.append(item)
        return expired

    def forget(self, memory_id: UUID, *, actor: UUID) -> MemoryItem:
        item = self._require(memory_id, actor=actor)
        item.status = MemoryStatus.FORGOTTEN
        item.forgotten_at = _utcnow()
        self._items[item.id] = item
        self._deindex_item(item.id, tenant_id=str(item.profile_id))
        return item

    def forget_subject(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        subject_key: str,
        project_id: UUID | None = None,
    ) -> list[MemoryItem]:
        """Forget every non-purged row for a subject (active + history)."""
        if actor != profile_id:
            raise IsolationError("Memory forget ACL: actor must equal profile_id")
        forgotten: list[MemoryItem] = []
        for item in list(self._items.values()):
            if item.purged or item.profile_id != profile_id:
                continue
            if item.project_id != project_id:
                continue
            if item.subject_key != subject_key:
                continue
            if item.status == MemoryStatus.FORGOTTEN:
                continue
            forgotten.append(self.forget(item.id, actor=actor))
        return forgotten

    def purge(self, memory_id: UUID, *, actor: UUID) -> None:
        """Hard suppression for isolation / deletion demos."""
        item = self._require(memory_id, actor=actor)
        item.status = MemoryStatus.FORGOTTEN
        item.forgotten_at = item.forgotten_at or _utcnow()
        item.purged = True
        item.content = ""
        self._items[item.id] = item
        self._deindex_item(item.id, tenant_id=str(item.profile_id))

    def export(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID | None = None,
        include_forgotten: bool = False,
    ) -> list[dict[str, Any]]:
        if actor != profile_id:
            raise IsolationError("Memory export ACL: actor must equal profile_id")
        rows = self.search(
            actor=actor,
            profile_id=profile_id,
            project_id=project_id,
            include_history=True,
            limit=10_000,
            hybrid=False,
        )
        if not include_forgotten:
            rows = [
                r
                for r in rows
                if r.status
                not in {
                    MemoryStatus.FORGOTTEN,
                    MemoryStatus.SUPERSEDED,
                    MemoryStatus.CONTRADICTED,
                    MemoryStatus.EXPIRED,
                }
            ]
        return [
            {
                "id": str(m.id),
                "kind": m.kind.value,
                "content": m.content,
                "preference_origin": m.preference_origin.value,
                "explicit": m.explicit,
                "confidence": m.confidence,
                "status": m.status.value,
                "version": m.version,
                "subject_key": m.subject_key,
                "project_id": str(m.project_id) if m.project_id else None,
                "expires_at": m.expires_at.isoformat() if m.expires_at else None,
                "created_at": m.created_at.isoformat(),
                "provenance": m.provenance,
                "parent_id": str(m.parent_id) if m.parent_id else None,
            }
            for m in rows
            if not m.purged
        ]

    # --- indexing ------------------------------------------------------------

    def _index_item(self, item: MemoryItem) -> None:
        if self._embeddings is None:
            return
        if item.status not in {MemoryStatus.ACTIVE, MemoryStatus.PENDING_RESOLUTION}:
            return
        try:
            self._embeddings.upsert_memory_vector(
                memory_id=item.id,
                text=item.content,
                tenant_id=str(item.profile_id),
                metadata={
                    "subject_key": item.subject_key,
                    "status": item.status.value,
                    "kind": item.kind.value,
                },
            )
            self._index_ops += 1
        except Exception:
            pass

    def _deindex_item(self, memory_id: UUID, *, tenant_id: str) -> None:
        if self._embeddings is None:
            return
        try:
            self._embeddings.delete_memory_vector(memory_id, tenant_id=tenant_id)
        except Exception:
            pass

    # --- internals -----------------------------------------------------------

    def _require(self, memory_id: UUID, *, actor: UUID) -> MemoryItem:
        try:
            item = self._items[memory_id]
        except KeyError as exc:
            raise NotFoundError(f"Unknown memory {memory_id}") from exc
        if item.purged:
            raise NotFoundError(f"Unknown memory {memory_id}")
        if item.profile_id != actor:
            raise IsolationError("Cross-profile memory access denied")
        return item

    def _active_for_subject(
        self,
        *,
        profile_id: UUID,
        project_id: UUID | None,
        subject_key: str,
    ) -> MemoryItem | None:
        candidates: list[MemoryItem] = []
        for item in self._items.values():
            if item.purged:
                continue
            if item.profile_id != profile_id:
                continue
            if item.project_id != project_id:
                continue
            if item.subject_key != subject_key:
                continue
            if item.status == MemoryStatus.ACTIVE:
                candidates.append(item)
        if not candidates:
            return None
        candidates.sort(key=lambda m: m.version, reverse=True)
        return candidates[0]

    @staticmethod
    def _default_subject(
        kind: MemoryKind,
        content: str,
        *,
        preference_origin: PreferenceOrigin = PreferenceOrigin.NONE,
    ) -> str:
        """Stable subject key — left-hand side of ':'/'=' keeps the key value-independent."""
        text = " ".join(content.strip().split())
        prefer_lhs = preference_origin in {
            PreferenceOrigin.EXPLICIT,
            PreferenceOrigin.INFERRED,
        } or kind == MemoryKind.SEMANTIC
        if prefer_lhs:
            for sep in (":", "="):
                if sep in text:
                    left = text.split(sep, 1)[0].strip().lower()
                    # Strip common preference wrappers like "[préférence] couleur"
                    if left.startswith("[") and "]" in left:
                        left = left.split("]", 1)[-1].strip() or left
                    if left:
                        return f"{kind.value}:{left[:64]}"
        snippet = text[:64].lower()
        return f"{kind.value}:{snippet}"
