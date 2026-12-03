"""Durable + in-memory artifact / canvas pin stores (Lot 4)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Protocol
from uuid import UUID, uuid4

from double_miroir.domain.entities import Artifact, ArtifactKind, ArtifactVersion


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


class ArtifactStore(Protocol):
    def upsert_artifact(self, artifact: Artifact) -> None: ...

    def get_artifact(self, artifact_id: UUID) -> Artifact | None: ...

    def list_artifacts(
        self,
        profile_id: UUID,
        *,
        project_id: UUID | None = None,
        conversation_id: UUID | None = None,
        kind: ArtifactKind | None = None,
    ) -> list[Artifact]: ...

    def upsert_version(self, version: ArtifactVersion) -> None: ...

    def list_versions(self, artifact_id: UUID) -> list[ArtifactVersion]: ...

    def queue_canvas_pin(self, conversation_id: UUID, pin: dict[str, Any]) -> None: ...

    def list_canvas_pins(
        self, conversation_id: UUID, *, include_consumed: bool = False
    ) -> list[dict[str, Any]]: ...

    def consume_canvas_pins(self, conversation_id: UUID) -> list[dict[str, Any]]: ...


class InMemoryArtifactStore:
    def __init__(self) -> None:
        self._artifacts: dict[UUID, Artifact] = {}
        self._versions: dict[UUID, list[ArtifactVersion]] = {}
        self._pins: dict[UUID, list[dict[str, Any]]] = {}

    def upsert_artifact(self, artifact: Artifact) -> None:
        self._artifacts[artifact.id] = artifact

    def get_artifact(self, artifact_id: UUID) -> Artifact | None:
        return self._artifacts.get(artifact_id)

    def list_artifacts(
        self,
        profile_id: UUID,
        *,
        project_id: UUID | None = None,
        conversation_id: UUID | None = None,
        kind: ArtifactKind | None = None,
    ) -> list[Artifact]:
        out = [a for a in self._artifacts.values() if a.profile_id == profile_id]
        if project_id is not None:
            out = [a for a in out if a.project_id == project_id]
        if conversation_id is not None:
            out = [a for a in out if a.conversation_id == conversation_id]
        if kind is not None:
            out = [a for a in out if a.kind is kind]
        return sorted(out, key=lambda a: a.updated_at, reverse=True)

    def upsert_version(self, version: ArtifactVersion) -> None:
        rows = self._versions.setdefault(version.artifact_id, [])
        for i, existing in enumerate(rows):
            if existing.version == version.version:
                rows[i] = version
                return
        rows.append(version)
        rows.sort(key=lambda v: v.version)

    def list_versions(self, artifact_id: UUID) -> list[ArtifactVersion]:
        return list(self._versions.get(artifact_id) or [])

    def queue_canvas_pin(self, conversation_id: UUID, pin: dict[str, Any]) -> None:
        row = {
            "id": str(uuid4()),
            "conversation_id": str(conversation_id),
            "consumed": False,
            "created_at": _utcnow().isoformat(),
            **pin,
        }
        self._pins.setdefault(conversation_id, []).append(row)

    def list_canvas_pins(
        self, conversation_id: UUID, *, include_consumed: bool = False
    ) -> list[dict[str, Any]]:
        rows = list(self._pins.get(conversation_id) or [])
        if not include_consumed:
            rows = [p for p in rows if not p.get("consumed")]
        return rows

    def consume_canvas_pins(self, conversation_id: UUID) -> list[dict[str, Any]]:
        rows = self.list_canvas_pins(conversation_id, include_consumed=False)
        for pin in rows:
            pin["consumed"] = True
        return [{k: v for k, v in p.items() if k != "consumed"} for p in rows]


class PostgresArtifactStore:
    def __init__(self, pg: Any) -> None:
        self.pg = pg

    def upsert_artifact(self, artifact: Artifact) -> None:
        self.pg.execute(
            """
            INSERT INTO artifacts (
              id, profile_id, project_id, conversation_id, kind, title,
              language, latest_version, created_at, updated_at
            ) VALUES (
              %s, %s, %s, %s, %s, %s,
              %s, %s, %s, %s
            )
            ON CONFLICT (id) DO UPDATE SET
              project_id = EXCLUDED.project_id,
              conversation_id = EXCLUDED.conversation_id,
              kind = EXCLUDED.kind,
              title = EXCLUDED.title,
              language = EXCLUDED.language,
              latest_version = EXCLUDED.latest_version,
              updated_at = EXCLUDED.updated_at
            """,
            (
                str(artifact.id),
                str(artifact.profile_id),
                str(artifact.project_id) if artifact.project_id else None,
                str(artifact.conversation_id) if artifact.conversation_id else None,
                artifact.kind.value,
                artifact.title,
                artifact.language,
                artifact.latest_version,
                artifact.created_at,
                artifact.updated_at,
            ),
        )

    def get_artifact(self, artifact_id: UUID) -> Artifact | None:
        rows = self.pg.fetchall(
            """
            SELECT id, profile_id, project_id, conversation_id, kind, title,
                   language, latest_version, created_at, updated_at
            FROM artifacts WHERE id = %s
            """,
            (str(artifact_id),),
        )
        if not rows:
            return None
        return self._artifact_from_row(rows[0])

    def list_artifacts(
        self,
        profile_id: UUID,
        *,
        project_id: UUID | None = None,
        conversation_id: UUID | None = None,
        kind: ArtifactKind | None = None,
    ) -> list[Artifact]:
        clauses = ["profile_id = %s"]
        params: list[Any] = [str(profile_id)]
        if project_id is not None:
            clauses.append("project_id = %s")
            params.append(str(project_id))
        if conversation_id is not None:
            clauses.append("conversation_id = %s")
            params.append(str(conversation_id))
        if kind is not None:
            clauses.append("kind = %s")
            params.append(kind.value)
        rows = self.pg.fetchall(
            f"""
            SELECT id, profile_id, project_id, conversation_id, kind, title,
                   language, latest_version, created_at, updated_at
            FROM artifacts
            WHERE {' AND '.join(clauses)}
            ORDER BY updated_at DESC
            """,
            tuple(params),
        )
        return [self._artifact_from_row(r) for r in rows]

    def upsert_version(self, version: ArtifactVersion) -> None:
        self.pg.execute(
            """
            INSERT INTO artifact_versions (
              id, artifact_id, version, content_ref, content_hash,
              summary, created_by_run_id, created_at
            ) VALUES (
              %s, %s, %s, %s, %s,
              %s, %s, %s
            )
            ON CONFLICT (artifact_id, version) DO UPDATE SET
              content_ref = EXCLUDED.content_ref,
              content_hash = EXCLUDED.content_hash,
              summary = EXCLUDED.summary,
              created_by_run_id = EXCLUDED.created_by_run_id
            """,
            (
                str(version.id),
                str(version.artifact_id),
                version.version,
                version.content_ref,
                version.content_hash,
                version.summary,
                str(version.created_by_run_id) if version.created_by_run_id else None,
                version.created_at,
            ),
        )

    def list_versions(self, artifact_id: UUID) -> list[ArtifactVersion]:
        rows = self.pg.fetchall(
            """
            SELECT id, artifact_id, version, content_ref, content_hash,
                   summary, created_by_run_id, created_at
            FROM artifact_versions
            WHERE artifact_id = %s
            ORDER BY version ASC
            """,
            (str(artifact_id),),
        )
        out: list[ArtifactVersion] = []
        for row in rows:
            out.append(
                ArtifactVersion(
                    id=UUID(str(row[0])),
                    artifact_id=UUID(str(row[1])),
                    version=int(row[2]),
                    content_ref=str(row[3] or ""),
                    content_hash=str(row[4] or ""),
                    summary=str(row[5] or ""),
                    created_by_run_id=UUID(str(row[6])) if row[6] else None,
                    created_at=_parse_dt(row[7]),
                )
            )
        return out

    def queue_canvas_pin(self, conversation_id: UUID, pin: dict[str, Any]) -> None:
        pin_id = uuid4()
        self.pg.execute(
            """
            INSERT INTO canvas_pins (
              id, conversation_id, profile_id, artifact_id, version, from_version,
              run_id, message_id, title, kind, payload, consumed, created_at
            ) VALUES (
              %s, %s, %s, %s, %s, %s,
              %s, %s, %s, %s, %s::jsonb, false, %s
            )
            """,
            (
                str(pin_id),
                str(conversation_id),
                str(pin.get("profile_id") or "") or None,
                str(pin["artifact_id"]),
                int(pin["version"]),
                int(pin["from_version"]) if pin.get("from_version") is not None else None,
                str(pin["run_id"]) if pin.get("run_id") else None,
                str(pin["message_id"]) if pin.get("message_id") else None,
                str(pin.get("title") or ""),
                str(pin.get("kind") or ""),
                json.dumps(pin, default=str),
                _utcnow(),
            ),
        )

    def list_canvas_pins(
        self, conversation_id: UUID, *, include_consumed: bool = False
    ) -> list[dict[str, Any]]:
        if include_consumed:
            rows = self.pg.fetchall(
                """
                SELECT id, payload, consumed, created_at
                FROM canvas_pins
                WHERE conversation_id = %s
                ORDER BY created_at ASC
                """,
                (str(conversation_id),),
            )
        else:
            rows = self.pg.fetchall(
                """
                SELECT id, payload, consumed, created_at
                FROM canvas_pins
                WHERE conversation_id = %s AND consumed = false
                ORDER BY created_at ASC
                """,
                (str(conversation_id),),
            )
        out: list[dict[str, Any]] = []
        for row in rows:
            payload = _as_dict(row[1])
            payload.setdefault("id", str(row[0]))
            payload["consumed"] = bool(row[2])
            payload.setdefault("created_at", _parse_dt(row[3]).isoformat())
            out.append(payload)
        return out

    def consume_canvas_pins(self, conversation_id: UUID) -> list[dict[str, Any]]:
        rows = self.list_canvas_pins(conversation_id, include_consumed=False)
        if not rows:
            return []
        self.pg.execute(
            """
            UPDATE canvas_pins
            SET consumed = true
            WHERE conversation_id = %s AND consumed = false
            """,
            (str(conversation_id),),
        )
        return [{k: v for k, v in p.items() if k != "consumed"} for p in rows]

    def _artifact_from_row(self, row: Any) -> Artifact:
        return Artifact(
            id=UUID(str(row[0])),
            profile_id=UUID(str(row[1])),
            project_id=UUID(str(row[2])) if row[2] else None,
            conversation_id=UUID(str(row[3])) if row[3] else None,
            kind=ArtifactKind(str(row[4])),
            title=str(row[5] or ""),
            language=str(row[6] or ""),
            latest_version=int(row[7] or 0),
            created_at=_parse_dt(row[8]),
            updated_at=_parse_dt(row[9]),
        )
