"""Durable memory rows + subject-level forget blocks (PostgreSQL)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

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

    from contextlib import contextmanager

    @contextmanager
    def mutation_lock(self, actor):
        import hashlib
        key=int.from_bytes(hashlib.sha256(("memory-mutation:"+str(actor)).encode()).digest()[:8],"big",signed=True)
        conn=self.pg._psycopg.connect(self.pg.dsn,autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_lock(%s)",(key,))
            yield
        finally:
            conn.close()

    def update_lifecycle(self,item,expected):
        from double_miroir.domain.errors import VersionConflictError
        rows=self.pg.fetchall("""UPDATE memory_items SET project_id=%s,conversation_id=%s,scope=%s,
            status=%s,version=%s,provenance=%s::jsonb WHERE id=%s AND profile_id=%s
            AND version=%s AND purged=false AND forgotten_at IS NULL RETURNING id""",
            (str(item.project_id) if item.project_id else None,
             str(item.conversation_id) if item.conversation_id else None,item.scope.value,
             item.status.value,item.version,json.dumps(item.provenance),str(item.id),str(item.profile_id),expected))
        if not rows:
            raise VersionConflictError("Memory changed; reload")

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
            WHERE memory_items.version <= EXCLUDED.version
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
        conversation_id: UUID | None = None,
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
        else:
            return []

        if conversation_id is None:
            clauses.append("scope NOT IN ('thread','temp')")
        else:
            clauses.append("(scope NOT IN ('thread','temp') OR conversation_id = %s)")
            params.append(str(conversation_id))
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

    @staticmethod
    def _active_scope(*, profile_id, project_id, conversation_id, include_profile, include_project):
        clauses = ["m.profile_id=%s", "m.purged=false", "m.status='active'",
                   "(m.expires_at IS NULL OR m.expires_at > now())",
                   "m.forgotten_at IS NULL", "m.scope <> 'temp'"]
        params = [str(profile_id)]
        scopes = []
        if include_profile:
            scopes.append("m.project_id IS NULL AND m.scope <> 'project'")
        if include_project and project_id is not None:
            scopes.append("m.project_id=%s")
            params.append(str(project_id))
        if not scopes:
            return None, []
        clauses.append("(" + " OR ".join("(" + s + ")" for s in scopes) + ")")
        if conversation_id is None:
            clauses.append("m.scope <> 'thread'")
        else:
            clauses.append("(m.scope <> 'thread' OR m.conversation_id=%s)")
            params.append(str(conversation_id))
        return " AND ".join(clauses), params

    def upsert_memory_embedding(self, item, result):
        # Existing embedding_docs registry; variable dimensions are stored as
        # JSON rather than truncating to the old optional vector(768) schema.
        # No raw memory content in the vector metadata.
        import hashlib
        digest = hashlib.sha256(item.content.encode()).hexdigest()
        self.pg.execute("""
            INSERT INTO embedding_docs
              (id, profile_id, project_id, source_kind, source_id, provider, model,
               dims, content_preview, metadata)
            SELECT %s,m.profile_id,m.project_id,'memory',m.id::text,%s,%s,%s,'',%s::jsonb
            FROM memory_items m WHERE m.id=%s AND m.profile_id=%s AND m.status='active'
              AND m.purged=false AND m.forgotten_at IS NULL AND m.content=%s
            ON CONFLICT (profile_id,source_kind,source_id,provider,model)
            DO UPDATE SET dims=EXCLUDED.dims, metadata=EXCLUDED.metadata,
                          project_id=EXCLUDED.project_id, content_preview=''
            """, (str(uuid4()), result.provider, result.model, result.dims,
                  json.dumps({"vector": result.embedding, "content_digest": digest}),
                  str(item.id), str(item.profile_id), item.content))

    def delete_memory_embedding(self, memory_id, *, profile_id):
        self.pg.execute("""
            DELETE FROM embedding_docs WHERE profile_id=%s
              AND source_kind='memory' AND source_id=%s
            """, (str(profile_id), str(memory_id)))

    def unindexed_memories(self, *, profile_id, project_id, conversation_id,
                           include_profile, include_project, model, limit=16):
        where, params = self._active_scope(
            profile_id=profile_id, project_id=project_id, conversation_id=conversation_id,
            include_profile=include_profile, include_project=include_project)
        if where is None:
            return []
        rows = self.pg.fetchall(f"""
            SELECT m.id FROM memory_items m WHERE {where}
            AND NOT EXISTS (SELECT 1 FROM embedding_docs e
                WHERE e.profile_id=m.profile_id AND e.source_kind='memory'
                  AND e.source_id=m.id::text AND e.provider='local-semantic' AND e.model=%s)
            ORDER BY m.created_at DESC,m.id LIMIT %s
            """, (*params, model, min(64,max(1,int(limit)))))
        return [item for row in rows if (item := self.get_item(UUID(str(row[0])))) is not None]

    def search_memory_embeddings(self, *, profile_id, project_id, conversation_id,
                                 include_profile, include_project, query, limit=32):
        import hashlib
        import math
        from double_miroir.app.embeddings.service import cosine
        where, params = self._active_scope(
            profile_id=profile_id, project_id=project_id, conversation_id=conversation_id,
            include_profile=include_profile, include_project=include_project)
        if where is None or query.stub or query.provider != "local-semantic":
            return []
        # Exact cosine over a bounded scoped candidate set. No mixed models
        # or dimensions, no cross-profile vector fetch, no dependency on pgvector.
        rows = self.pg.fetchall(f"""
            SELECT m.id,m.content,e.metadata FROM memory_items m
            JOIN embedding_docs e ON e.profile_id=m.profile_id AND e.source_id=m.id::text
              AND e.source_kind='memory'
            WHERE {where} AND e.provider=%s AND e.model=%s AND e.dims=%s
            ORDER BY m.created_at DESC,m.id LIMIT 4096
            """, (*params, query.provider, query.model, query.dims))
        hits = []
        for mid, content, metadata in rows:
            meta = metadata if isinstance(metadata, dict) else json.loads(metadata)
            if meta.get("content_digest") != hashlib.sha256(content.encode()).hexdigest():
                continue
            vec = meta.get("vector")
            if not isinstance(vec, list) or len(vec) != query.dims:
                continue
            try:
                values = [float(x) for x in vec]
                if not all(math.isfinite(x) for x in values):
                    continue
                hits.append({"id": str(mid), "score": cosine(query.embedding, values)})
            except (TypeError, ValueError):
                continue
        hits.sort(key=lambda hit: hit["score"], reverse=True)
        return hits[:max(0,int(limit))]

    def has_memory_exclusions(self, profile_id: UUID) -> bool:
        return bool(self.pg.fetchall("""
            SELECT 1 FROM memory_subject_blocks WHERE profile_id=%s
            UNION ALL
            SELECT 1 FROM memory_items WHERE profile_id=%s
              AND (purged=true OR forgotten_at IS NOT NULL OR status='archived'
                   OR jsonb_array_length(CASE WHEN jsonb_typeof(provenance->'previous_locations')='array' THEN provenance->'previous_locations' ELSE '[]'::jsonb END)>0)
            LIMIT 1
            """, (str(profile_id), str(profile_id))))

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
