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

    def resolve_for_admission(
        self,
        *,
        actor: UUID,
        project_id: UUID | None,
        source_ids: list[str] | None,
    ) -> dict[str, Any]:
        """Map public project-source IDs and legacy attachment/ref IDs to corpus refs.

        Same plan for SPA and ``/v1/turns``. Revoked / unknown / detached IDs are
        kept in the plan with an explicit status and excluded from admission.
        """
        raw = [str(s) for s in (source_ids or []) if str(s).strip()]
        if not raw:
            return {
                "resolved": [],
                "admitted_source_ids": [],
                "rejected": [],
            }

        by_public: dict[str, ProjectSource] = {}
        by_ref: dict[str, ProjectSource] = {}
        if project_id is not None:
            # Include revoked so a public/ref id cannot be re-admitted after retrait.
            for src in self._list_including_revoked(actor=actor, project_id=project_id):
                by_public[str(src.id)] = src
                if src.ref_id:
                    # Prefer an active link when several share a ref.
                    prev = by_ref.get(str(src.ref_id))
                    if prev is None or (prev.revoked_at is not None and src.revoked_at is None):
                        by_ref[str(src.ref_id)] = src

        resolved: list[dict[str, Any]] = []
        admitted: list[str] = []
        rejected: list[dict[str, Any]] = []
        seen_admit: set[str] = set()

        for raw_token in raw:
            # Optional pin: ``ref_or_id@digest`` rejects stale revisions.
            expected_rev: str | None = None
            raw_id = raw_token
            if "@" in raw_token:
                head, _, tail = raw_token.partition("@")
                if head and tail:
                    raw_id, expected_rev = head, tail

            src = by_public.get(raw_id) or by_ref.get(raw_id)
            forbidden = False
            if src is None:
                # Direct UUID lookup (API may pass public id without project filter).
                try:
                    src = self._lookup(UUID(raw_id), actor=actor)
                except IsolationError:
                    # Cross-profile → forbidden (never legacy-admit).
                    forbidden = True
                    src = None
                except (ValueError, NotFoundError):
                    src = None

            if forbidden:
                item = {
                    "input_id": raw_token,
                    "public_id": None,
                    "ref_id": None,
                    "kind": None,
                    "revision": None,
                    "status": "forbidden",
                }
                resolved.append(item)
                rejected.append(item)
                continue

            if src is None:
                # Legacy attachment id not linked as project_source — still admit
                # as corpus source_id when it looks like a UUID (compat).
                try:
                    UUID(raw_id)
                except ValueError:
                    item = {
                        "input_id": raw_token,
                        "public_id": None,
                        "ref_id": None,
                        "kind": None,
                        "revision": None,
                        "status": "unknown",
                    }
                    resolved.append(item)
                    rejected.append(item)
                    continue
                if expected_rev:
                    # Pin without project-source digest → cannot verify → reject.
                    item = {
                        "input_id": raw_token,
                        "public_id": None,
                        "ref_id": raw_id,
                        "kind": "attachment",
                        "revision": None,
                        "expected_revision": expected_rev,
                        "status": "stale",
                    }
                    resolved.append(item)
                    rejected.append(item)
                    continue
                item = {
                    "input_id": raw_token,
                    "public_id": None,
                    "ref_id": raw_id,
                    "kind": "attachment",
                    "revision": None,
                    "status": "ok",
                }
                resolved.append(item)
                if raw_id not in seen_admit:
                    admitted.append(raw_id)
                    seen_admit.add(raw_id)
                continue

            if src.project_id != project_id:
                item = {
                    "input_id": raw_token,
                    "public_id": str(src.id),
                    "ref_id": src.ref_id,
                    "kind": src.kind,
                    "revision": (src.metadata or {}).get("digest"),
                    "status": "detached",
                }
                resolved.append(item)
                rejected.append(item)
                continue

            if src.revoked_at is not None:
                item = {
                    "input_id": raw_token,
                    "public_id": str(src.id),
                    "ref_id": src.ref_id,
                    "kind": src.kind,
                    "revision": (src.metadata or {}).get("digest"),
                    "status": "revoked",
                }
                resolved.append(item)
                rejected.append(item)
                continue

            rights = (src.metadata or {}).get("rights") or {}
            mode = str(rights.get("mode") or "read").lower()
            if mode in {"deny", "forbidden", "none", "blocked"}:
                item = {
                    "input_id": raw_token,
                    "public_id": str(src.id),
                    "ref_id": src.ref_id,
                    "kind": src.kind,
                    "revision": (src.metadata or {}).get("digest"),
                    "status": "forbidden",
                }
                resolved.append(item)
                rejected.append(item)
                continue

            current_rev = str((src.metadata or {}).get("digest") or "")
            if expected_rev and current_rev and expected_rev != current_rev:
                item = {
                    "input_id": raw_token,
                    "public_id": str(src.id),
                    "ref_id": src.ref_id,
                    "kind": src.kind,
                    "revision": current_rev,
                    "expected_revision": expected_rev,
                    "status": "stale",
                }
                resolved.append(item)
                rejected.append(item)
                continue

            ref = src.ref_id or str(src.id)
            item = {
                "input_id": raw_token,
                "public_id": str(src.id),
                "ref_id": ref,
                "kind": src.kind,
                "revision": current_rev or (src.metadata or {}).get("digest"),
                "label": src.label,
                "status": "ok",
            }
            resolved.append(item)
            if ref not in seen_admit:
                admitted.append(ref)
                seen_admit.add(ref)

        return {
            "resolved": resolved,
            "admitted_source_ids": admitted,
            "rejected": rejected,
        }

    def _list_including_revoked(
        self, *, actor: UUID, project_id: UUID
    ) -> list[ProjectSource]:
        if self.store is not None and hasattr(self.store, "list_for_project"):
            try:
                return self.store.list_for_project(
                    profile_id=actor,
                    project_id=project_id,
                    selected_only=False,
                    include_revoked=True,
                )
            except TypeError:
                pass
        out = [
            s
            for s in self._items.values()
            if s.project_id == project_id and s.profile_id == actor
        ]
        out.sort(key=lambda s: s.created_at)
        return out

    def _lookup(self, source_id: UUID, *, actor: UUID) -> ProjectSource:
        return self._require(source_id, actor=actor)

    def _require(self, source_id: UUID, *, actor: UUID) -> ProjectSource:
        src = self._items.get(source_id)
        if self.store is not None and hasattr(self.store, "get"):
            src = self.store.get(source_id)
            if src is not None:
                self._items[source_id] = src
            else:
                self._items.pop(source_id, None)
        if src is None:
            raise NotFoundError(f"Unknown project source {source_id}")
        if src.profile_id != actor:
            raise IsolationError("Cross-profile project source access denied")
        return src
