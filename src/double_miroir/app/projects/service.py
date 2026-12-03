"""Project sources selection + memory policy helpers (Lot 3 + contre-audit lot 5)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from double_miroir.domain.errors import IsolationError, NotFoundError


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class ProjectSource:
    id: UUID
    project_id: UUID
    profile_id: UUID
    kind: str = "attachment"  # attachment|local|remote|url
    label: str = ""
    ref_id: str = ""
    uri: str = ""
    selected: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=_utcnow)
    revoked_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "project_id": str(self.project_id),
            "profile_id": str(self.profile_id),
            "kind": self.kind,
            "label": self.label,
            "ref_id": self.ref_id,
            "uri": self.uri,
            "selected": self.selected,
            "metadata": self.metadata,
            "created_at": self.created_at.isoformat(),
            "revoked_at": self.revoked_at.isoformat() if self.revoked_at else None,
        }


class ProjectSourcesService:
    """Selection registry — durable when a store is provided."""

    def __init__(self, store: Any | None = None) -> None:
        self.store = store
        # Local cache always kept; store mirrors for restart.
        self._items: dict[UUID, ProjectSource] = {}
        if store is not None and hasattr(store, "_items"):
            # Shared in-memory store: reuse its map as the source of truth.
            self._items = store._items  # noqa: SLF001

    def add(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID,
        kind: str,
        label: str = "",
        ref_id: str = "",
        uri: str = "",
        selected: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> ProjectSource:
        if actor != profile_id:
            raise IsolationError("Project source ACL")
        src = ProjectSource(
            id=uuid4(),
            project_id=project_id,
            profile_id=profile_id,
            kind=kind,
            label=label or ref_id or uri or kind,
            ref_id=ref_id,
            uri=uri,
            selected=selected,
            metadata=dict(metadata or {}),
        )
        self._items[src.id] = src
        if self.store is not None and hasattr(self.store, "upsert"):
            self.store.upsert(src)
        return src

    def list_for_project(
        self,
        *,
        actor: UUID,
        project_id: UUID,
        selected_only: bool = False,
    ) -> list[ProjectSource]:
        if self.store is not None and hasattr(self.store, "list_for_project"):
            # Prefer store (PG or shared memory) when available.
            try:
                return self.store.list_for_project(
                    profile_id=actor,
                    project_id=project_id,
                    selected_only=selected_only,
                    include_revoked=False,
                )
            except TypeError:
                pass
        out = [
            s
            for s in self._items.values()
            if s.project_id == project_id
            and s.profile_id == actor
            and s.revoked_at is None
            and (not selected_only or s.selected)
        ]
        out.sort(key=lambda s: s.created_at)
        return out

    def set_selected(
        self, source_id: UUID, *, actor: UUID, selected: bool
    ) -> ProjectSource:
        src = self._require(source_id, actor=actor)
        src.selected = selected
        self._items[source_id] = src
        if self.store is not None and hasattr(self.store, "upsert"):
            self.store.upsert(src)
        return src

    def revoke(self, source_id: UUID, *, actor: UUID) -> ProjectSource:
        src = self._require(source_id, actor=actor)
        src.revoked_at = _utcnow()
        src.selected = False
        self._items[source_id] = src
        if self.store is not None and hasattr(self.store, "upsert"):
            self.store.upsert(src)
        return src

    def selected_ref_ids(self, *, actor: UUID, project_id: UUID) -> list[str]:
        return [
            s.ref_id or str(s.id)
            for s in self.list_for_project(
                actor=actor, project_id=project_id, selected_only=True
            )
        ]

    def _require(self, source_id: UUID, *, actor: UUID) -> ProjectSource:
        src = self._items.get(source_id)
        if src is None and self.store is not None and hasattr(self.store, "get"):
            src = self.store.get(source_id)
            if src is not None:
                self._items[source_id] = src
        if src is None:
            raise NotFoundError(f"Unknown project source {source_id}")
        if src.profile_id != actor:
            raise IsolationError("Cross-profile project source access denied")
        return src
