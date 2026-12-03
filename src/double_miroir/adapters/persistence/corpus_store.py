"""Durable + in-memory corpus index stores (contre-audit lot 5)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Protocol
from uuid import UUID

from double_miroir.app.corpus.service import CorpusEntry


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


class CorpusStore(Protocol):
    def upsert_entry(self, entry: CorpusEntry) -> None: ...

    def list_entries(
        self,
        *,
        profile_id: UUID | None = None,
        project_id: UUID | None = None,
        include_revoked: bool = True,
    ) -> list[CorpusEntry]: ...

    def revoke_by_source(
        self, *, profile_id: UUID, source_id: str, revoked_at: datetime | None = None
    ) -> int: ...


class InMemoryCorpusStore:
    """Shared process store — survives CorpusService recreation (restart sim)."""

    def __init__(self) -> None:
        self._items: dict[UUID, CorpusEntry] = {}

    def upsert_entry(self, entry: CorpusEntry) -> None:
        self._items[entry.id] = entry

    def list_entries(
        self,
        *,
        profile_id: UUID | None = None,
        project_id: UUID | None = None,
        include_revoked: bool = True,
    ) -> list[CorpusEntry]:
        out: list[CorpusEntry] = []
        for entry in self._items.values():
            if profile_id is not None and entry.profile_id != profile_id:
                continue
            if project_id is not None and entry.project_id not in {None, project_id}:
                continue
            if not include_revoked and entry.revoked_at is not None:
                continue
            out.append(entry)
        out.sort(key=lambda e: e.created_at)
        return out

    def revoke_by_source(
        self, *, profile_id: UUID, source_id: str, revoked_at: datetime | None = None
    ) -> int:
        now = revoked_at or _utcnow()
        n = 0
        for entry in list(self._items.values()):
            if entry.profile_id != profile_id:
                continue
            if entry.source_id == source_id or (
                entry.attachment_id and str(entry.attachment_id) == source_id
            ):
                entry.revoked_at = now
                self._items[entry.id] = entry
                n += 1
        return n


class PostgresCorpusStore:
    def __init__(self, pg: Any) -> None:
        self.pg = pg

    def upsert_entry(self, entry: CorpusEntry) -> None:
        self.pg.execute(
            """
            INSERT INTO corpus_index_entries (
              id, profile_id, project_id, source_kind, source_id, attachment_id,
              segment_id, path, title, text, tokens, digest, byte_size,
              metadata, created_at, revoked_at
            ) VALUES (
              %s, %s, %s, %s, %s, %s,
              %s, %s, %s, %s, %s, %s, %s,
              %s::jsonb, %s, %s
            )
            ON CONFLICT (id) DO UPDATE SET
              profile_id = EXCLUDED.profile_id,
              project_id = EXCLUDED.project_id,
              source_kind = EXCLUDED.source_kind,
              source_id = EXCLUDED.source_id,
              attachment_id = EXCLUDED.attachment_id,
              path = EXCLUDED.path,
              title = EXCLUDED.title,
              text = EXCLUDED.text,
              tokens = EXCLUDED.tokens,
              digest = EXCLUDED.digest,
              byte_size = EXCLUDED.byte_size,
              metadata = EXCLUDED.metadata,
              revoked_at = EXCLUDED.revoked_at
            """,
            (
                str(entry.id),
                str(entry.profile_id),
                str(entry.project_id) if entry.project_id else None,
                entry.source_kind,
                entry.source_id,
                str(entry.attachment_id) if entry.attachment_id else None,
                None,
                entry.path,
                entry.title,
                entry.text,
                entry.tokens,
                entry.digest,
                int(entry.byte_size),
                json.dumps(entry.metadata or {}),
                entry.created_at,
                entry.revoked_at,
            ),
        )

    def list_entries(
        self,
        *,
        profile_id: UUID | None = None,
        project_id: UUID | None = None,
        include_revoked: bool = True,
    ) -> list[CorpusEntry]:
        clauses: list[str] = []
        params: list[Any] = []
        if profile_id is not None:
            clauses.append("profile_id = %s")
            params.append(str(profile_id))
        if project_id is not None:
            clauses.append("(project_id IS NULL OR project_id = %s)")
            params.append(str(project_id))
        if not include_revoked:
            clauses.append("revoked_at IS NULL")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.pg.fetchall(
            f"""
            SELECT id, profile_id, project_id, source_kind, source_id, attachment_id,
                   path, title, text, tokens, digest, byte_size, metadata,
                   created_at, revoked_at
            FROM corpus_index_entries
            {where}
            ORDER BY created_at ASC
            """,
            tuple(params),
        )
        out: list[CorpusEntry] = []
        for row in rows:
            out.append(
                CorpusEntry(
                    id=UUID(str(row[0])),
                    profile_id=UUID(str(row[1])),
                    project_id=UUID(str(row[2])) if row[2] else None,
                    source_kind=str(row[3] or "attachment"),
                    source_id=str(row[4] or ""),
                    attachment_id=UUID(str(row[5])) if row[5] else None,
                    path=str(row[6] or ""),
                    title=str(row[7] or ""),
                    text=str(row[8] or ""),
                    tokens=str(row[9] or ""),
                    digest=str(row[10] or ""),
                    byte_size=int(row[11] or 0),
                    metadata=_as_dict(row[12]),
                    created_at=_parse_dt(row[13]) or _utcnow(),
                    revoked_at=_parse_dt(row[14]),
                )
            )
        return out

    def revoke_by_source(
        self, *, profile_id: UUID, source_id: str, revoked_at: datetime | None = None
    ) -> int:
        now = revoked_at or _utcnow()
        before = self.pg.fetchall(
            """
            SELECT id FROM corpus_index_entries
            WHERE profile_id = %s
              AND (source_id = %s OR CAST(attachment_id AS TEXT) = %s)
              AND revoked_at IS NULL
            """,
            (str(profile_id), source_id, source_id),
        )
        if not before:
            return 0
        self.pg.execute(
            """
            UPDATE corpus_index_entries
            SET revoked_at = %s
            WHERE profile_id = %s
              AND (source_id = %s OR CAST(attachment_id AS TEXT) = %s)
              AND revoked_at IS NULL
            """,
            (now, str(profile_id), source_id, source_id),
        )
        return len(before)
