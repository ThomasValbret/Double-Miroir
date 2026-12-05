"""Durable + in-memory stores for provider connections (Lot 2)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from double_miroir.app.connections.service import ProviderConnection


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


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return list(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return list(parsed) if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []
    return []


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


def row_to_connection(row: tuple[Any, ...] | dict[str, Any]) -> ProviderConnection:
    if isinstance(row, dict):
        d = row
    else:
        keys = (
            "id",
            "profile_id",
            "kind",
            "label",
            "models",
            "base_url",
            "enabled",
            "revision",
            "source",
            "configured",
            "authenticated",
            "inference_ok",
            "verified_capabilities",
            "efforts",
            "api_key_sealed",
            "created_at",
            "updated_at",
        )
        d = dict(zip(keys, row, strict=False))
    profile_raw = d.get("profile_id")
    return ProviderConnection(
        id=UUID(str(d["id"])),
        kind=str(d.get("kind") or ""),
        label=str(d.get("label") or ""),
        models=[str(m) for m in _as_list(d.get("models")) if str(m).strip()],
        base_url=str(d.get("base_url") or ""),
        enabled=bool(d.get("enabled", True)),
        revision=int(d.get("revision") or 1),
        source=str(d.get("source") or "ui"),
        configured=bool(d.get("configured", True)),
        authenticated=bool(d.get("authenticated", False)),
        inference_ok=bool(d.get("inference_ok", False)),
        verified_capabilities=_as_dict(d.get("verified_capabilities")),
        efforts=[str(e) for e in _as_list(d.get("efforts"))]
        or ["auto", "rapide", "approfondi"],
        profile_id=UUID(str(profile_raw)) if profile_raw else None,
        created_at=_parse_dt(d.get("created_at")),
        updated_at=_parse_dt(d.get("updated_at")),
        api_key_sealed=str(d.get("api_key_sealed") or ""),
    )


class MemoryConnectionStore:
    """Process-local durable stand-in (survives ConnectionService rebuilds)."""

    def __init__(self) -> None:
        self._rows: dict[UUID, ProviderConnection] = {}

    def upsert(self, conn: ProviderConnection) -> None:
        self._rows[conn.id] = ProviderConnection(
            id=conn.id,
            kind=conn.kind,
            label=conn.label,
            models=list(conn.models),
            base_url=conn.base_url,
            enabled=conn.enabled,
            revision=conn.revision,
            source=conn.source,
            configured=conn.configured,
            authenticated=conn.authenticated,
            inference_ok=conn.inference_ok,
            verified_capabilities=dict(conn.verified_capabilities),
            efforts=list(conn.efforts),
            profile_id=conn.profile_id,
            created_at=conn.created_at,
            updated_at=conn.updated_at,
            api_key_sealed=conn.api_key_sealed,
        )

    def delete(self, connection_id: UUID) -> None:
        self._rows.pop(connection_id, None)

    def list_all(self) -> list[ProviderConnection]:
        return [self._rows[k] for k in sorted(self._rows, key=lambda i: str(i))]

    def get(self, connection_id: UUID) -> ProviderConnection | None:
        return self._rows.get(connection_id)


class PostgresConnectionStore:
    """PostgreSQL-backed connection registry."""

    def __init__(self, pg: Any) -> None:
        self.pg = pg

    def upsert(self, conn: ProviderConnection) -> None:
        self.pg.execute(
            """
            INSERT INTO provider_connections (
              id, profile_id, kind, label, models, base_url, enabled, revision,
              source, configured, authenticated, inference_ok,
              verified_capabilities, efforts, api_key_sealed, created_at, updated_at
            ) VALUES (
              %s, %s, %s, %s, %s::jsonb, %s, %s, %s,
              %s, %s, %s, %s,
              %s::jsonb, %s::jsonb, %s, %s, %s
            )
            ON CONFLICT (id) DO UPDATE SET
              profile_id = EXCLUDED.profile_id,
              kind = EXCLUDED.kind,
              label = EXCLUDED.label,
              models = EXCLUDED.models,
              base_url = EXCLUDED.base_url,
              enabled = EXCLUDED.enabled,
              revision = EXCLUDED.revision,
              source = EXCLUDED.source,
              configured = EXCLUDED.configured,
              authenticated = EXCLUDED.authenticated,
              inference_ok = EXCLUDED.inference_ok,
              verified_capabilities = EXCLUDED.verified_capabilities,
              efforts = EXCLUDED.efforts,
              api_key_sealed = EXCLUDED.api_key_sealed,
              updated_at = EXCLUDED.updated_at
            """,
            (
                str(conn.id),
                str(conn.profile_id) if conn.profile_id else None,
                conn.kind,
                conn.label,
                json.dumps(list(conn.models)),
                conn.base_url,
                conn.enabled,
                int(conn.revision),
                conn.source,
                conn.configured,
                conn.authenticated,
                conn.inference_ok,
                json.dumps(dict(conn.verified_capabilities)),
                json.dumps(list(conn.efforts)),
                conn.api_key_sealed,
                conn.created_at,
                conn.updated_at,
            ),
        )

    def replace_revision(self, conn: ProviderConnection, *, expected_revision: int) -> bool:
        rows = self.pg.fetchall(
            """UPDATE provider_connections SET label=%s,models=%s::jsonb,base_url=%s,
                 enabled=%s,revision=%s,authenticated=%s,inference_ok=%s,
                 verified_capabilities=%s::jsonb,api_key_sealed=%s,updated_at=%s
               WHERE id=%s AND revision=%s RETURNING id""",
            (conn.label, json.dumps(conn.models), conn.base_url, conn.enabled,
             conn.revision, conn.authenticated, conn.inference_ok,
             json.dumps(conn.verified_capabilities), conn.api_key_sealed, conn.updated_at,
             str(conn.id), expected_revision),
        )
        return bool(rows)

    def record_probe(self, conn: ProviderConnection, *, expected_revision: int) -> bool:
        """A stale probe cannot restore a revoked key or overwrite configuration."""
        rows = self.pg.fetchall(
            """UPDATE provider_connections
               SET inference_ok = %s, verified_capabilities = %s::jsonb, updated_at = %s
               WHERE id = %s AND revision = %s AND enabled
               RETURNING id""",
            (conn.inference_ok, json.dumps(conn.verified_capabilities), conn.updated_at,
             str(conn.id), expected_revision),
        )
        return bool(rows)

    def delete(self, connection_id: UUID) -> None:
        self.pg.execute(
            "DELETE FROM provider_connections WHERE id = %s",
            (str(connection_id),),
        )

    def list_all(self) -> list[ProviderConnection]:
        rows = self.pg.fetchall(
            """
            SELECT id, profile_id, kind, label, models, base_url, enabled, revision,
                   source, configured, authenticated, inference_ok,
                   verified_capabilities, efforts, api_key_sealed,
                   created_at, updated_at
            FROM provider_connections
            ORDER BY created_at ASC
            """
        )
        return [row_to_connection(row) for row in rows]

    def get(self, connection_id: UUID) -> ProviderConnection | None:
        rows = self.pg.fetchall(
            """
            SELECT id, profile_id, kind, label, models, base_url, enabled, revision,
                   source, configured, authenticated, inference_ok,
                   verified_capabilities, efforts, api_key_sealed,
                   created_at, updated_at
            FROM provider_connections WHERE id = %s
            """,
            (str(connection_id),),
        )
        if not rows:
            return None
        return row_to_connection(rows[0])
