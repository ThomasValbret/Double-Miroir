"""Durable + in-memory project_sources stores (contre-audit lot 5)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Protocol
from uuid import UUID

from double_miroir.app.projects.service import ProjectSource


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    if isinstance(value, str) and value:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    return None


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return dict(parsed) if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


class ProjectSourceStore(Protocol):
    def upsert(self, source: ProjectSource) -> None: ...

    def get(self, source_id: UUID) -> ProjectSource | None: ...

    def list_for_project(
        self,
        *,
        profile_id: UUID,
        project_id: UUID,
        selected_only: bool = False,
        include_revoked: bool = False,
    ) -> list[ProjectSource]: ...


class InMemoryProjectSourceStore:
    def __init__(self) -> None:
        self._items: dict[UUID, ProjectSource] = {}

    def upsert(self, source: ProjectSource) -> None:
        self._items[source.id] = source

    def get(self, source_id: UUID) -> ProjectSource | None:
        return self._items.get(source_id)

    def list_for_project(
        self,
        *,
        profile_id: UUID,
        project_id: UUID,
        selected_only: bool = False,
        include_revoked: bool = False,
    ) -> list[ProjectSource]:
        out = [
            s
            for s in self._items.values()
            if s.project_id == project_id
            and s.profile_id == profile_id
            and (include_revoked or s.revoked_at is None)
            and (not selected_only or s.selected)
        ]
        out.sort(key=lambda s: s.created_at)
        return out


class PostgresProjectSourceStore:
    def __init__(self, pg: Any) -> None:
        self.pg = pg

    def upsert(self, source: ProjectSource) -> None:
        self.pg.execute(
            """
            INSERT INTO project_sources (
              id, project_id, profile_id, kind, label, ref_id, uri,
              selected, metadata, created_at, revoked_at
            ) VALUES (
              %s, %s, %s, %s, %s, %s, %s,
              %s, %s::jsonb, %s, %s
            )
            ON CONFLICT (id) DO UPDATE SET
              kind = EXCLUDED.kind,
              label = EXCLUDED.label,
              ref_id = EXCLUDED.ref_id,
              uri = EXCLUDED.uri,
              selected = EXCLUDED.selected,
              metadata = EXCLUDED.metadata,
              revoked_at = EXCLUDED.revoked_at
            """,
            (
                str(source.id),
                str(source.project_id),
                str(source.profile_id),
                source.kind,
                source.label,
                source.ref_id,
                source.uri,
                bool(source.selected),
                json.dumps(source.metadata or {}),
                source.created_at,
                source.revoked_at,
            ),
        )

    def get(self, source_id: UUID) -> ProjectSource | None:
        rows = self.pg.fetchall(
            """
            SELECT id, project_id, profile_id, kind, label, ref_id, uri,
                   selected, metadata, created_at, revoked_at
            FROM project_sources WHERE id = %s
            """,
            (str(source_id),),
        )
        if not rows:
            return None
        return self._row(rows[0])

    def list_for_project(
        self,
        *,
        profile_id: UUID,
        project_id: UUID,
        selected_only: bool = False,
        include_revoked: bool = False,
    ) -> list[ProjectSource]:
        clauses = ["project_id = %s", "profile_id = %s"]
        params: list[Any] = [str(project_id), str(profile_id)]
        if not include_revoked:
            clauses.append("revoked_at IS NULL")
        if selected_only:
            clauses.append("selected = true")
        rows = self.pg.fetchall(
            f"""
            SELECT id, project_id, profile_id, kind, label, ref_id, uri,
                   selected, metadata, created_at, revoked_at
            FROM project_sources
            WHERE {" AND ".join(clauses)}
            ORDER BY created_at ASC
            """,
            tuple(params),
        )
        return [self._row(r) for r in rows]

    def _row(self, row: tuple[Any, ...]) -> ProjectSource:
        return ProjectSource(
            id=UUID(str(row[0])),
            project_id=UUID(str(row[1])),
            profile_id=UUID(str(row[2])),
            kind=str(row[3] or "attachment"),
            label=str(row[4] or ""),
            ref_id=str(row[5] or ""),
            uri=str(row[6] or ""),
            selected=bool(row[7]),
            metadata=_as_dict(row[8]),
            created_at=_parse_dt(row[9]) or _utcnow(),
            revoked_at=_parse_dt(row[10]),
        )
