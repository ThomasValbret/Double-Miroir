"""Resolve memory read/write policy once per turn (inherit | project | off).

Invariant: profile provenance is never silently rewritten as project just
because a ``project_id`` is present. Temporary threads isolate durable memory.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from double_miroir.domain.entities import MemoryItem, MemoryScope, Project


MEMORY_MODES = frozenset({"inherit", "project", "off"})


@dataclass(frozen=True)
class ResolvedMemoryPolicy:
    """Command-level memory gates shared by recall, tools, extract, and API."""

    mode: str  # inherit | project | off
    allow_read: bool
    allow_write: bool
    include_profile: bool
    include_project: bool
    force_project_writes: bool
    project_id: UUID | None
    temporary: bool
    durable_persist: bool  # False for temporary threads

    def as_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "allow_read": self.allow_read,
            "allow_write": self.allow_write,
            "include_profile": self.include_profile,
            "include_project": self.include_project,
            "force_project_writes": self.force_project_writes,
            "project_id": str(self.project_id) if self.project_id else None,
            "temporary": self.temporary,
            "durable_persist": self.durable_persist,
        }


def normalize_memory_mode(raw: str | None) -> str:
    text = (raw or "inherit").strip().lower()
    if text in MEMORY_MODES:
        return text
    aliases = {
        "hériter": "inherit",
        "heriter": "inherit",
        "parent": "inherit",
        "projet": "project",
        "aucune": "off",
        "none": "off",
        "disabled": "off",
    }
    return aliases.get(text, "inherit")


def resolve_memory_policy(
    *,
    project: Project | None = None,
    project_id: UUID | None = None,
    memory_policy: str | None = None,
    temporary: bool = False,
) -> ResolvedMemoryPolicy:
    """Resolve once at admission. ``thread`` scope stays conversation-exact."""
    pid = project_id or (project.id if project is not None else None)
    raw = memory_policy
    if raw is None and project is not None:
        raw = getattr(project, "memory_policy", None)
    mode = normalize_memory_mode(raw)

    if temporary:
        # Temporary thread: recall still possible for the turn, but durable
        # writes are isolated (temp scope / no long-term persist).
        return ResolvedMemoryPolicy(
            mode=mode if mode != "off" else "off",
            allow_read=mode != "off",
            allow_write=mode != "off",
            include_profile=mode == "inherit",
            include_project=mode in {"inherit", "project"} and pid is not None,
            force_project_writes=mode == "project",
            project_id=pid,
            temporary=True,
            durable_persist=False,
        )

    if mode == "off":
        return ResolvedMemoryPolicy(
            mode="off",
            allow_read=False,
            allow_write=False,
            include_profile=False,
            include_project=False,
            force_project_writes=False,
            project_id=pid,
            temporary=False,
            durable_persist=False,
        )

    if mode == "project":
        return ResolvedMemoryPolicy(
            mode="project",
            allow_read=True,
            allow_write=True,
            include_profile=False,
            include_project=pid is not None,
            force_project_writes=True,
            project_id=pid,
            temporary=False,
            durable_persist=True,
        )

    # inherit
    return ResolvedMemoryPolicy(
        mode="inherit",
        allow_read=True,
        allow_write=True,
        include_profile=True,
        include_project=pid is not None,
        force_project_writes=False,
        project_id=pid,
        temporary=False,
        durable_persist=True,
    )


def filter_memories_for_policy(
    rows: list[MemoryItem],
    policy: ResolvedMemoryPolicy,
) -> list[MemoryItem]:
    """Apply resolved gates to already-fetched candidates."""
    if not policy.allow_read:
        return []
    out: list[MemoryItem] = []
    for item in rows:
        scope = getattr(item, "scope", MemoryScope.PROFILE) or MemoryScope.PROFILE
        # Profile-scoped rows (no project_id) need include_profile.
        if item.project_id is None and scope in {
            MemoryScope.PROFILE,
            MemoryScope.TEMP,
        }:
            if not policy.include_profile:
                continue
        elif item.project_id is not None or scope is MemoryScope.PROJECT:
            if not policy.include_project:
                continue
            if (
                policy.project_id is not None
                and item.project_id is not None
                and item.project_id != policy.project_id
            ):
                continue
        out.append(item)
    return out


def apply_write_scope(
    *,
    policy: ResolvedMemoryPolicy,
    requested_scope: str,
    project_id: UUID | None,
) -> tuple[str, UUID | None]:
    """Return (scope, project_id) honoring force_project_writes / temporary.

    Never converts an explicit profile provenance into project unless mode is
    ``project`` (forced) or the caller already asked for project.
    """
    if not policy.allow_write:
        return requested_scope or "profile", None

    scope = (requested_scope or "profile").strip().lower() or "profile"
    pid = project_id if project_id is not None else policy.project_id

    if policy.temporary and not policy.durable_persist:
        return "temp", pid if policy.force_project_writes else None

    if policy.force_project_writes:
        if pid is None:
            # Cannot force project without an id — refuse write by returning off-scope.
            return "project", None
        return "project", pid

    if scope == "project":
        return "project", pid
    if scope == "thread":
        return "thread", pid
    if scope == "temp":
        return "temp", pid
    # profile (or unknown) — keep profile; do NOT attach project_id implicitly.
    return "profile", None
