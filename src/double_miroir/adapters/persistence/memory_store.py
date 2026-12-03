"""Durable memory rows + subject-level forget blocks (PostgreSQL)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from double_miroir.adapters.persistence.postgres import Postgres
from double_miroir.domain.entities import (
    MemoryClaimType,
    MemoryItem,
    MemoryKind,
    MemoryScope,
    MemoryStatus,
    PreferenceOrigin,
)

_NIL = UUID("00000000-0000-0000-0000-000000000000")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _project_key(project_id: UUID | None) -> UUID:
    return project_id if project_id is not None else _NIL


class PostgresMemoryStore:
    """CRUD for memory_items + memory_subject_blocks."""

    def __init__(self, pg: Postgres) -> None:
        self.pg = pg

    def upsert_item(self, item: MemoryItem) -> None:
        self.pg.execute(
            """
            INSERT INTO memory_items (
              id, profile_id, project_id, kind, content, explicit, preference_origin,
              confidence, expires_at, version, parent_id, status, contradiction_of,
              subject_key, provenance, created_at, forgotten_at, purged,
              claim_type, scope, origin, passage, conversation_id
            ) VALUES (
              %s, %s, %s, %s, %s, %s, %s,
              %s, %s, %s, %s, %s, %s,
              %s, %s::jsonb, %s, %s, %s,
              %s, %s, %s, %s, %s
            )
            ON CONFLICT (id) DO UPDATE SET
              content = EXCLUDED.content,
              explicit = EXCLUDED.explicit,
              preference_origin = EXCLUDED.preference_origin,
              confidence = EXCLUDED.confidence,
              expires_at = EXCLUDED.expires_at,
              version = EXCLUDED.version,
              parent_id = EXCLUDED.parent_id,
              status = EXCLUDED.status,
              contradiction_of = EXCLUDED.contradiction_of,
              subject_key = EXCLUDED.subject_key,
              provenance = EXCLUDED.provenance,
              forgotten_at = EXCLUDED.forgotten_at,
              purged = EXCLUDED.purged,
              claim_type = EXCLUDED.claim_type,
              scope = EXCLUDED.scope,
              origin = EXCLUDED.origin,
              passage = EXCLUDED.passage,
              conversation_id = EXCLUDED.conversation_id
            """,
            (
                str(item.id),
                str(item.profile_id),
                str(item.project_id) if item.project_id else None,
                item.kind.value,
                item.content,
                bool(item.explicit),
                item.preference_origin.value,
                float(item.confidence),
                item.expires_at,
                int(item.version),
                str(item.parent_id) if item.parent_id else None,
                item.status.value,
                str(item.contradiction_of) if item.contradiction_of else None,
                item.subject_key,
                json.dumps(item.provenance or {}),
                item.created_at,
                item.forgotten_at,
                bool(item.purged),
                item.claim_type.value,
                item.scope.value,
                item.origin or "",
                item.passage or "",
                str(item.conversation_id) if item.conversation_id else None,
            ),
        )

    def get_item(self, memory_id: UUID) -> MemoryItem | None:
        rows = self.pg.fetchall(
            """
            SELECT id, profile_id, project_id, kind, content, explicit, preference_origin,
                   confidence, expires_at, version, parent_id, status, contradiction_of,
                   subject_key, provenance, created_at, forgotten_at, purged,
                   COALESCE(claim_type, 'assertion'), COALESCE(scope, 'profile'),
                   COALESCE(origin, ''), COALESCE(passage, ''), conversation_id
            FROM memory_items WHERE id = %s
            """,
            (str(memory_id),),
        )
        if not rows:
            return None
        return self._row_to_item(rows[0])

    def list_for_profile(
        self,
        *,
        profile_id: UUID,
        project_id: UUID | None = None,
        include_purged: bool = False,
    ) -> list[MemoryItem]:
        select_cols = """
                SELECT id, profile_id, project_id, kind, content, explicit, preference_origin,
                       confidence, expires_at, version, parent_id, status, contradiction_of,
                       subject_key, provenance, created_at, forgotten_at, purged,
                       COALESCE(claim_type, 'assertion'), COALESCE(scope, 'profile'),
                       COALESCE(origin, ''), COALESCE(passage, ''), conversation_id
                FROM memory_items
        """
        if project_id is None:
            rows = self.pg.fetchall(
                select_cols
                + """
                WHERE profile_id = %s
                ORDER BY created_at DESC
                """,
                (str(profile_id),),
            )
        else:
            rows = self.pg.fetchall(
                select_cols
                + """
                WHERE profile_id = %s AND (project_id IS NULL OR project_id = %s)
                ORDER BY created_at DESC
                """,
                (str(profile_id), str(project_id)),
            )
        out: list[MemoryItem] = []
        for row in rows:
            item = self._row_to_item(row)
            if item.purged and not include_purged:
                continue
            out.append(item)
        return out

    def lexical_search(
        self,
        *,
        profile_id: UUID,
        query: str,
        limit: int = 32,
        project_id: UUID | None = None,
        statuses: list[str] | None = None,
        include_profile_rows: bool = True,
        include_project_rows: bool = True,
        terms: list[str] | None = None,
    ) -> list[UUID]:
        """Filtered lexical SQL — actor/project/status/limit, no full scan.

        Prefer budgeted content ``terms`` (OR) over a raw natural-language
        phrase for FTS / ILIKE. Chat stays lexical — no pgvector here.
        """
        q = (query or "").strip()
        term_list = [t.strip().lower() for t in (terms or []) if t and t.strip()]
        if not term_list and q:
            # Last resort: split query, never pass a huge phrase as one ILIKE.
            term_list = [t for t in q.lower().split() if len(t) >= 3][:8]
        if not term_list:
            return []

        clauses = ["profile_id = %s", "purged = false"]
        params: list[Any] = [str(profile_id)]

        if statuses:
            clauses.append("status = ANY(%s)")
            params.append(list(statuses))

        scope_bits: list[str] = []
        if include_profile_rows:
            scope_bits.append("project_id IS NULL")
        if include_project_rows and project_id is not None:
            scope_bits.append("project_id = %s")
            params.append(str(project_id))
        elif include_project_rows and project_id is None:
            # No project context: still allow project rows only if caller wants
            # them without a filter (rare); default keep profile-only.
            pass
        if scope_bits:
            clauses.append("(" + " OR ".join(scope_bits) + ")")
        elif not include_profile_rows and not include_project_rows:
            return []

        where = " AND ".join(clauses)
        # Sanitize tokens for to_tsquery (alphanumeric / underscore only).
        safe_terms = [re.sub(r"[^a-z0-9à-ÿ_]", "", t) for t in term_list]
        safe_terms = [t for t in safe_terms if t]
        if not safe_terms:
            return []
        tsquery = " | ".join(safe_terms)

        # Prefer FTS (french → simple); rank by overlap then version.
        for config in ("french", "simple"):
            try:
                rows = self.pg.fetchall(
                    f"""
                    SELECT id FROM memory_items
                    WHERE {where}
                      AND to_tsvector(%s, coalesce(content,'') || ' ' || coalesce(subject_key,''))
                          @@ to_tsquery(%s, %s)
                    ORDER BY
                      ts_rank_cd(
                        to_tsvector(%s, coalesce(content,'') || ' ' || coalesce(subject_key,'')),
                        to_tsquery(%s, %s)
                      ) DESC,
                      version DESC,
                      created_at DESC
                    LIMIT %s
                    """,
                    (
                        *params,
                        config,
                        config,
                        tsquery,
                        config,
                        config,
                        tsquery,
                        int(limit),
                    ),
                )
                if rows:
                    return [UUID(str(r[0])) for r in rows]
            except Exception:
                continue

        # ILIKE fallback on individual terms (never the whole phrase).
        like_bits: list[str] = []
        like_params: list[Any] = []
        for t in safe_terms:
            like_bits.append("(content ILIKE %s OR subject_key ILIKE %s)")
            like_params.extend([f"%{t}%", f"%{t}%"])
        rows = self.pg.fetchall(
            f"""
            SELECT id FROM memory_items
            WHERE {where}
              AND ({' OR '.join(like_bits)})
            ORDER BY version DESC, created_at DESC
            LIMIT %s
            """,
            (*params, *like_params, int(limit)),
        )
        return [UUID(str(r[0])) for r in rows]

    def block_subject(
        self,
        *,
        profile_id: UUID,
        subject_key: str,
        project_id: UUID | None = None,
        reason: str = "forget",
    ) -> None:
        pk = _project_key(project_id)
        self.pg.execute(
            """
            INSERT INTO memory_subject_blocks (profile_id, project_id, subject_key, reason)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (profile_id, project_id, subject_key) DO UPDATE SET
              blocked_at = now(),
              reason = EXCLUDED.reason
            """,
            (str(profile_id), str(pk), subject_key, reason),
        )

    def unblock_subject(
        self,
        *,
        profile_id: UUID,
        subject_key: str,
        project_id: UUID | None = None,
    ) -> None:
        pk = _project_key(project_id)
        self.pg.execute(
            """
            DELETE FROM memory_subject_blocks
            WHERE profile_id = %s AND project_id = %s AND subject_key = %s
            """,
            (str(profile_id), str(pk), subject_key),
        )

    def is_blocked(
        self,
        *,
        profile_id: UUID,
        subject_key: str,
        project_id: UUID | None = None,
    ) -> bool:
        pk = _project_key(project_id)
        rows = self.pg.fetchall(
            """
            SELECT 1 FROM memory_subject_blocks
            WHERE profile_id = %s AND project_id = %s AND subject_key = %s
            LIMIT 1
            """,
            (str(profile_id), str(pk), subject_key),
        )
        return bool(rows)

    @staticmethod
    def _row_to_item(row: tuple[Any, ...]) -> MemoryItem:
        prov = row[14] or {}
        if isinstance(prov, str):
            try:
                prov = json.loads(prov)
            except json.JSONDecodeError:
                prov = {}
        claim = MemoryClaimType.ASSERTION
        scope = MemoryScope.PROFILE
        origin = ""
        passage = ""
        conversation_id = None
        if len(row) > 18:
            try:
                claim = MemoryClaimType(str(row[18] or "assertion"))
            except ValueError:
                claim = MemoryClaimType.ASSERTION
            try:
                scope = MemoryScope(str(row[19] or "profile"))
            except ValueError:
                scope = MemoryScope.PROFILE
            origin = str(row[20] or "")
            passage = str(row[21] or "")
            if len(row) > 22 and row[22]:
                conversation_id = UUID(str(row[22]))
        return MemoryItem(
            id=UUID(str(row[0])),
            profile_id=UUID(str(row[1])),
            project_id=UUID(str(row[2])) if row[2] else None,
            conversation_id=conversation_id,
            kind=MemoryKind(str(row[3])),
            content=str(row[4] or ""),
            explicit=bool(row[5]),
            preference_origin=PreferenceOrigin(str(row[6] or "none")),
            claim_type=claim,
            scope=scope,
            origin=origin,
            passage=passage,
            confidence=float(row[7] or 1.0),
            expires_at=row[8],
            version=int(row[9] or 1),
            parent_id=UUID(str(row[10])) if row[10] else None,
            status=MemoryStatus(str(row[11] or "active")),
            contradiction_of=UUID(str(row[12])) if row[12] else None,
            subject_key=str(row[13] or ""),
            provenance=dict(prov) if isinstance(prov, dict) else {},
            created_at=row[15] or _utcnow(),
            forgotten_at=row[16],
            purged=bool(row[17]),
        )
