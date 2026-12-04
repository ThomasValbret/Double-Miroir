"""Durable versioned conversation compaction (PostgreSQL + in-memory fallback)."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

from double_miroir.domain.entities import CompactionVersion


class InMemoryCompactionStore:
    """Process-local stand-in used by tests without DATABASE_URL."""

    def __init__(self) -> None:
        self._by_conv: dict[UUID, list[CompactionVersion]] = {}

    def latest(self, conversation_id: UUID) -> CompactionVersion | None:
        rows = self._by_conv.get(conversation_id) or []
        return rows[-1] if rows else None

    def append(
        self,
        *,
        conversation_id: UUID,
        profile_id: UUID,
        summary: str,
        fingerprint: str,
        message_ids: list[str] | None = None,
    ) -> CompactionVersion:
        prior = self.latest(conversation_id)
        version = (prior.version + 1) if prior else 1
        row = CompactionVersion(
            id=uuid4(),
            conversation_id=conversation_id,
            profile_id=profile_id,
            version=version,
            summary=summary,
            fingerprint=fingerprint,
            message_ids=list(message_ids or []),
        )
        self._by_conv.setdefault(conversation_id, []).append(row)
        return row

    def list_versions(self, conversation_id: UUID) -> list[CompactionVersion]:
        return list(self._by_conv.get(conversation_id) or [])

    def invalidate_profile(self, profile_id: UUID) -> int:
        """Drop durable checkpoints for a profile (forget / revocation)."""
        drop = [
            cid
            for cid, rows in self._by_conv.items()
            if any(r.profile_id == profile_id for r in rows)
        ]
        for cid in drop:
            self._by_conv.pop(cid, None)
        return len(drop)

    def invalidate_conversation(self, conversation_id: UUID) -> int:
        existed = 1 if conversation_id in self._by_conv else 0
        self._by_conv.pop(conversation_id, None)
        return existed


class PostgresCompactionStore:
    """Persists compaction versions so restart keeps the working summary."""

    def __init__(self, pg: Any) -> None:
        self.pg = pg

    def latest(self, conversation_id: UUID) -> CompactionVersion | None:
        rows = self.pg.fetchall(
            """
            SELECT id, conversation_id, profile_id, version, summary,
                   fingerprint, message_ids, created_at
            FROM conversation_compactions
            WHERE conversation_id = %s
            ORDER BY version DESC
            LIMIT 1
            """,
            (str(conversation_id),),
        )
        if not rows:
            return None
        return self._row(rows[0])

    def append(
        self,
        *,
        conversation_id: UUID,
        profile_id: UUID,
        summary: str,
        fingerprint: str,
        message_ids: list[str] | None = None,
    ) -> CompactionVersion:
        prior = self.latest(conversation_id)
        version = (prior.version + 1) if prior else 1
        row = CompactionVersion(
            id=uuid4(),
            conversation_id=conversation_id,
            profile_id=profile_id,
            version=version,
            summary=summary,
            fingerprint=fingerprint,
            message_ids=list(message_ids or []),
        )
        self.pg.execute(
            """
            INSERT INTO conversation_compactions (
              id, conversation_id, profile_id, version, summary,
              fingerprint, message_ids, created_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s)
            ON CONFLICT (conversation_id, version) DO UPDATE SET
              summary = EXCLUDED.summary,
              fingerprint = EXCLUDED.fingerprint,
              message_ids = EXCLUDED.message_ids
            """,
            (
                str(row.id),
                str(row.conversation_id),
                str(row.profile_id),
                int(row.version),
                row.summary,
                row.fingerprint,
                json.dumps(row.message_ids),
                row.created_at,
            ),
        )
        return row

    def list_versions(self, conversation_id: UUID) -> list[CompactionVersion]:
        rows = self.pg.fetchall(
            """
            SELECT id, conversation_id, profile_id, version, summary,
                   fingerprint, message_ids, created_at
            FROM conversation_compactions
            WHERE conversation_id = %s
            ORDER BY version ASC
            """,
            (str(conversation_id),),
        )
        return [self._row(r) for r in rows]

    def invalidate_profile(self, profile_id: UUID) -> int:
        """Drop durable checkpoints for a profile (forget / revocation)."""
        rows = self.pg.fetchall(
            """
            SELECT COUNT(*) FROM conversation_compactions WHERE profile_id = %s
            """,
            (str(profile_id),),
        )
        n = int(rows[0][0]) if rows else 0
        self.pg.execute(
            "DELETE FROM conversation_compactions WHERE profile_id = %s",
            (str(profile_id),),
        )
        return n

    def invalidate_conversation(self, conversation_id: UUID) -> int:
        rows = self.pg.fetchall(
            """
            SELECT COUNT(*) FROM conversation_compactions WHERE conversation_id = %s
            """,
            (str(conversation_id),),
        )
        n = int(rows[0][0]) if rows else 0
        self.pg.execute(
            "DELETE FROM conversation_compactions WHERE conversation_id = %s",
            (str(conversation_id),),
        )
        return n

    @staticmethod
    def _row(r: tuple[Any, ...]) -> CompactionVersion:
        ids = r[6] or []
        if isinstance(ids, str):
            try:
                ids = json.loads(ids)
            except json.JSONDecodeError:
                ids = []
        return CompactionVersion(
            id=UUID(str(r[0])),
            conversation_id=UUID(str(r[1])),
            profile_id=UUID(str(r[2])),
            version=int(r[3] or 1),
            summary=str(r[4] or ""),
            fingerprint=str(r[5] or ""),
            message_ids=[str(x) for x in (ids or [])],
            created_at=r[7],
        )
