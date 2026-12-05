"""Durable metadata for read connectors; credentials remain in adapters."""
from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any
from uuid import UUID


class PostgresConnectorRuntimeStore:
    def __init__(self, pg: Any, kind: str) -> None:
        if kind not in {"local-folder", "remote-session"}:
            raise ValueError("Invalid connector state kind")
        self.pg = pg
        self.kind = kind

    @contextmanager
    def locked(self, identity: UUID):
        # One transaction and advisory lock for sync/revoke + corpus ingestion.
        # Nested pg.execute/fetchall use savepoints on the same connection.
        with self.pg._lock, self.pg._conn.transaction():
            self.pg.fetchall("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                             (f"connector:{self.kind}:{identity}",))
            yield

    def get(self, identity: UUID) -> dict | None:
        rows = self.pg.fetchall(
            "SELECT payload FROM connector_runtime_state WHERE kind=%s AND id=%s",
            (self.kind, str(identity)),
        )
        return dict(rows[0][0]) if rows else None

    def list(self, profile_id: UUID | None = None) -> list[dict]:
        sql = "SELECT payload FROM connector_runtime_state WHERE kind=%s"
        params = (self.kind,)
        if profile_id is not None:
            sql += " AND profile_id=%s"
            params += (str(profile_id),)
        return [dict(row[0]) for row in self.pg.fetchall(sql + " ORDER BY id", params)]

    def put(self, payload: dict) -> None:
        self.pg.execute(
            """INSERT INTO connector_runtime_state (kind,id,profile_id,project_id,payload)
               VALUES (%s,%s,%s,%s,%s::jsonb)
               ON CONFLICT (kind,id) DO UPDATE SET payload=EXCLUDED.payload,updated_at=now()
               WHERE connector_runtime_state.profile_id=EXCLUDED.profile_id
                 AND connector_runtime_state.project_id IS NOT DISTINCT FROM EXCLUDED.project_id""",
            (self.kind, payload["id"], payload["profile_id"], payload.get("project_id"),
             json.dumps(payload)),
        )
