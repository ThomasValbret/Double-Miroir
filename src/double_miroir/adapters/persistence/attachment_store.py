"""Durable + in-memory attachment / segment stores (Lot 3)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Protocol
from uuid import UUID, uuid4

from double_miroir.app.attachments.service import AttachmentRecord, AttachmentSegment


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    if isinstance(value, str) and value:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    return _utcnow()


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


class AttachmentStore(Protocol):
    def upsert(self, record: AttachmentRecord) -> None: ...

    def get(self, attachment_id: UUID) -> AttachmentRecord | None: ...

    def list_for(
        self,
        profile_id: UUID,
        *,
        project_id: UUID | None = None,
        include_revoked: bool = False,
    ) -> list[AttachmentRecord]: ...

    def revoke(self, attachment_id: UUID) -> None: ...

    def upsert_segments(self, attachment_id: UUID, segments: list[AttachmentSegment]) -> None: ...

    def list_segments(
        self, attachment_id: UUID, *, version: int | None = None
    ) -> list[AttachmentSegment]: ...


class InMemoryAttachmentStore:
    def __init__(self) -> None:
        self._items: dict[UUID, AttachmentRecord] = {}
        self._segments: dict[UUID, list[AttachmentSegment]] = {}

    def upsert(self, record: AttachmentRecord) -> None:
        self._items[record.id] = record

    def get(self, attachment_id: UUID) -> AttachmentRecord | None:
        return self._items.get(attachment_id)

    def list_for(
        self,
        profile_id: UUID,
        *,
        project_id: UUID | None = None,
        include_revoked: bool = False,
    ) -> list[AttachmentRecord]:
        out: list[AttachmentRecord] = []
        for item in self._items.values():
            if item.profile_id != profile_id:
                continue
            if project_id is not None and item.project_id not in {None, project_id}:
                continue
            if not include_revoked and item.revoked_at is not None:
                continue
            out.append(item)
        out.sort(key=lambda a: a.created_at, reverse=True)
        return out

    def revoke(self, attachment_id: UUID) -> None:
        item = self._items.get(attachment_id)
        if item is None:
            return
        item.revoked_at = _utcnow()
        self._items[attachment_id] = item

    def upsert_segments(self, attachment_id: UUID, segments: list[AttachmentSegment]) -> None:
        self._segments[attachment_id] = list(segments)

    def list_segments(
        self, attachment_id: UUID, *, version: int | None = None
    ) -> list[AttachmentSegment]:
        rows = list(self._segments.get(attachment_id) or [])
        if version is not None:
            rows = [s for s in rows if s.version == version]
        return rows


class PostgresAttachmentStore:
    def __init__(self, pg: Any) -> None:
        self.pg = pg

    def upsert(self, record: AttachmentRecord) -> None:
        self.pg.execute(
            """
            INSERT INTO attachments (
              id, profile_id, project_id, filename, content_type, byte_size,
              content_hash, storage_ref, format, parse_status, parse_result,
              untrusted, provenance, rights, segment_version, created_at, updated_at,
              revoked_at, transcript, transcript_edited, modality
            ) VALUES (
              %s, %s, %s, %s, %s, %s,
              %s, %s, %s, %s, %s::jsonb,
              %s, %s::jsonb, %s::jsonb, %s, %s, %s,
              %s, %s, %s, %s
            )
            ON CONFLICT (id) DO UPDATE SET
              project_id = EXCLUDED.project_id,
              filename = EXCLUDED.filename,
              content_type = EXCLUDED.content_type,
              byte_size = EXCLUDED.byte_size,
              content_hash = EXCLUDED.content_hash,
              storage_ref = EXCLUDED.storage_ref,
              format = EXCLUDED.format,
              parse_status = EXCLUDED.parse_status,
              parse_result = EXCLUDED.parse_result,
              untrusted = EXCLUDED.untrusted,
              provenance = EXCLUDED.provenance,
              rights = EXCLUDED.rights,
              segment_version = EXCLUDED.segment_version,
              updated_at = EXCLUDED.updated_at,
              revoked_at = EXCLUDED.revoked_at,
              transcript = EXCLUDED.transcript,
              transcript_edited = EXCLUDED.transcript_edited,
              modality = EXCLUDED.modality
            """,
            (
                str(record.id),
                str(record.profile_id),
                str(record.project_id) if record.project_id else None,
                record.filename,
                record.content_type,
                record.byte_size,
                record.content_hash,
                record.storage_ref,
                record.format,
                record.parse_status,
                json.dumps(record.parse_result),
                record.untrusted,
                json.dumps(record.provenance),
                json.dumps(record.rights),
                record.segment_version,
                record.created_at,
                record.updated_at,
                record.revoked_at,
                record.transcript,
                bool(record.transcript_edited),
                record.modality or "",
            ),
        )

    def get(self, attachment_id: UUID) -> AttachmentRecord | None:
        rows = self.pg.fetchall(
            """
            SELECT id, profile_id, project_id, filename, content_type, byte_size,
                   content_hash, storage_ref, format, parse_status, parse_result,
                   untrusted, provenance, rights, segment_version, created_at,
                   updated_at, revoked_at, transcript, transcript_edited, modality
            FROM attachments WHERE id = %s
            """,
            (str(attachment_id),),
        )
        if not rows:
            return None
        return self._row_to_record(rows[0])

    def list_for(
        self,
        profile_id: UUID,
        *,
        project_id: UUID | None = None,
        include_revoked: bool = False,
    ) -> list[AttachmentRecord]:
        sql = """
            SELECT id, profile_id, project_id, filename, content_type, byte_size,
                   content_hash, storage_ref, format, parse_status, parse_result,
                   untrusted, provenance, rights, segment_version, created_at,
                   updated_at, revoked_at, transcript, transcript_edited, modality
            FROM attachments
            WHERE profile_id = %s
        """
        params: list[Any] = [str(profile_id)]
        if project_id is not None:
            sql += " AND (project_id IS NULL OR project_id = %s)"
            params.append(str(project_id))
        if not include_revoked:
            sql += " AND revoked_at IS NULL"
        sql += " ORDER BY created_at DESC"
        rows = self.pg.fetchall(sql, tuple(params))
        return [self._row_to_record(r) for r in rows]

    def revoke(self, attachment_id: UUID) -> None:
        self.pg.execute(
            "UPDATE attachments SET revoked_at = now(), updated_at = now() WHERE id = %s",
            (str(attachment_id),),
        )

    def upsert_segments(self, attachment_id: UUID, segments: list[AttachmentSegment]) -> None:
        for seg in segments:
            self.pg.execute(
                """
                INSERT INTO attachment_segments (
                  id, attachment_id, version, path, page, start_offset, end_offset,
                  kind, text, digest, provenance, rights, created_at
                ) VALUES (
                  %s, %s, %s, %s, %s, %s, %s,
                  %s, %s, %s, %s::jsonb, %s::jsonb, %s
                )
                ON CONFLICT (attachment_id, version, path, start_offset, end_offset, kind)
                DO UPDATE SET
                  text = EXCLUDED.text,
                  digest = EXCLUDED.digest,
                  provenance = EXCLUDED.provenance,
                  rights = EXCLUDED.rights,
                  page = EXCLUDED.page
                """,
                (
                    str(seg.id),
                    str(attachment_id),
                    seg.version,
                    seg.path,
                    seg.page,
                    seg.start,
                    seg.end,
                    seg.kind,
                    seg.text,
                    seg.digest,
                    json.dumps(seg.provenance),
                    json.dumps(seg.rights),
                    seg.created_at,
                ),
            )

    def list_segments(
        self, attachment_id: UUID, *, version: int | None = None
    ) -> list[AttachmentSegment]:
        sql = """
            SELECT id, attachment_id, version, path, page, start_offset, end_offset,
                   kind, text, digest, provenance, rights, created_at
            FROM attachment_segments
            WHERE attachment_id = %s
        """
        params: list[Any] = [str(attachment_id)]
        if version is not None:
            sql += " AND version = %s"
            params.append(version)
        sql += " ORDER BY version ASC, start_offset ASC"
        rows = self.pg.fetchall(sql, tuple(params))
        return [self._row_to_segment(r) for r in rows]

    def _row_to_record(self, r: tuple[Any, ...]) -> AttachmentRecord:
        transcript = str(r[18]) if len(r) > 18 and r[18] is not None else None
        transcript_edited = bool(r[19]) if len(r) > 19 else False
        modality = str(r[20] or "") if len(r) > 20 else ""
        return AttachmentRecord(
            id=UUID(str(r[0])),
            profile_id=UUID(str(r[1])),
            project_id=UUID(str(r[2])) if r[2] else None,
            filename=str(r[3]),
            content_type=str(r[4] or "application/octet-stream"),
            byte_size=int(r[5] or 0),
            content_hash=str(r[6]),
            storage_ref=str(r[7]),
            format=str(r[8] or "unknown"),
            parse_status=str(r[9] or "pending"),
            parse_result=_as_dict(r[10]),
            untrusted=bool(r[11]),
            provenance=_as_dict(r[12]),
            rights=_as_dict(r[13]) or {"mode": "read", "owner_only": True},
            segment_version=int(r[14] or 1),
            created_at=_parse_dt(r[15]),
            updated_at=_parse_dt(r[16]),
            revoked_at=_parse_dt(r[17]) if r[17] else None,
            transcript=transcript,
            transcript_edited=transcript_edited,
            modality=modality,
        )

    def _row_to_segment(self, r: tuple[Any, ...]) -> AttachmentSegment:
        return AttachmentSegment(
            id=UUID(str(r[0])),
            attachment_id=UUID(str(r[1])),
            version=int(r[2] or 1),
            path=str(r[3] or ""),
            page=int(r[4]) if r[4] is not None else None,
            start=int(r[5] or 0),
            end=int(r[6] or 0),
            kind=str(r[7] or "span"),
            text=str(r[8] or ""),
            digest=str(r[9] or ""),
            provenance=_as_dict(r[10]),
            rights=_as_dict(r[11]) or {"mode": "read", "owner_only": True},
            created_at=_parse_dt(r[12]),
        )


def new_segment_id() -> UUID:
    return uuid4()
