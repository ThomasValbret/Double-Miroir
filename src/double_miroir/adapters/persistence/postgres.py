"""Minimal PostgreSQL access for runs and the event journal."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
import hashlib

from double_miroir.resources import resource_path
from typing import Any
from uuid import UUID

from double_miroir.domain.entities import Run, RunEvent
from double_miroir.domain.states import RunState

MIGRATIONS_DIR = resource_path("db/migrations")


class Postgres:
    """Thin psycopg wrapper. Optional when DATABASE_URL is unset.

    One lock serializes access: the run executor and SSE readers may share the
    process-level store without corrupting the underlying connection.
    """

    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = dsn or os.environ.get("DATABASE_URL")
        if not self.dsn:
            raise RuntimeError("DATABASE_URL is not set")
        import psycopg

        self._psycopg = psycopg
        self._conn = psycopg.connect(self.dsn, autocommit=False)
        self._lock = threading.RLock()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def execute(self, sql: str, params: tuple[Any, ...] | None = None) -> None:
        # The transaction context rolls back on SQL or commit failure before
        # releasing the shared connection lock. Never replay a failed write.
        with self._lock, self._conn.transaction():
            with self._conn.cursor() as cur:
                cur.execute(sql, params)

    def fetchall(self, sql: str, params: tuple[Any, ...] | None = None) -> list[tuple]:
        with self._lock, self._conn.transaction():
            with self._conn.cursor() as cur:
                cur.execute(sql, params)
                return cur.fetchall()

    def upsert_run(self, run: Run) -> None:
        self.execute(
            """
            INSERT INTO runs (
              id, conversation_id, profile_id, project_id, state, goal,
              budget, checkpoint_id, cancel_requested,
              provider, model, prompt_package_id, instruction_versions,
              user_message_id, assistant_message_id,
              created_at, updated_at
            ) VALUES (
              %s, %s, %s, %s, %s, %s,
              %s::jsonb, %s, %s,
              %s, %s, %s, %s::jsonb,
              %s, %s,
              %s, %s
            )
            ON CONFLICT (id) DO UPDATE SET
              state = EXCLUDED.state,
              goal = EXCLUDED.goal,
              budget = EXCLUDED.budget,
              checkpoint_id = EXCLUDED.checkpoint_id,
              cancel_requested = runs.cancel_requested OR EXCLUDED.cancel_requested,
              provider = EXCLUDED.provider,
              model = EXCLUDED.model,
              prompt_package_id = EXCLUDED.prompt_package_id,
              instruction_versions = EXCLUDED.instruction_versions,
              user_message_id = EXCLUDED.user_message_id,
              assistant_message_id = EXCLUDED.assistant_message_id,
              updated_at = EXCLUDED.updated_at
            """,
            (
                str(run.id),
                str(run.conversation_id),
                str(run.profile_id),
                str(run.project_id) if run.project_id else None,
                run.state.value,
                run.goal,
                run.budget.model_dump_json(),
                run.checkpoint_id,
                run.cancel_requested,
                run.provider,
                run.model,
                str(run.prompt_package_id) if run.prompt_package_id else None,
                json.dumps(run.instruction_versions),
                str(run.user_message_id) if run.user_message_id else None,
                str(run.assistant_message_id) if run.assistant_message_id else None,
                run.created_at,
                run.updated_at,
            ),
        )

    def append_event(self, event: RunEvent) -> None:
        self.execute(
            """
            INSERT INTO run_events (
              id, run_id, seq, event_type, state, payload, created_at
            ) VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s)
            """,
            (
                str(event.id),
                str(event.run_id),
                event.seq,
                event.event_type,
                event.state.value if event.state else None,
                json.dumps(event.payload),
                event.created_at,
            ),
        )

    def next_event_seq(self, run_id: UUID) -> int:
        rows = self.fetchall(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM run_events WHERE run_id = %s",
            (str(run_id),),
        )
        return int(rows[0][0])

    def list_events(self, run_id: UUID) -> list[RunEvent]:
        rows = self.fetchall(
            """
            SELECT id, run_id, seq, event_type, state, payload, created_at
            FROM run_events WHERE run_id = %s ORDER BY seq ASC
            """,
            (str(run_id),),
        )
        events: list[RunEvent] = []
        for row in rows:
            payload = row[5] if isinstance(row[5], dict) else json.loads(row[5] or "{}")
            events.append(
                RunEvent(
                    id=UUID(str(row[0])),
                    run_id=UUID(str(row[1])),
                    seq=int(row[2]),
                    event_type=row[3],
                    state=RunState(row[4]) if row[4] else None,
                    payload=payload,
                    created_at=row[6],
                )
            )
        return events


def apply_migrations(dsn: str | None = None) -> list[str]:
    """Apply SQL files in db/migrations in lexical order. Returns applied names."""
    paths = sorted(MIGRATIONS_DIR.glob("*.sql"))
    if not paths:
        raise RuntimeError("No SQL migrations found; installation incomplete")
    pg = Postgres(dsn)
    try:
        # Serialize migrators on a single database. The session lock is
        # released on close, even after an unsuccessful migration.
        pg.fetchall("SELECT pg_advisory_lock(473672839192715)")
        pg.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
              filename TEXT PRIMARY KEY,
              applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        applied_rows = pg.fetchall("SELECT filename FROM schema_migrations")
        applied = {r[0] for r in applied_rows}
        done: list[str] = []
        for path in paths:
            if path.name in applied:
                continue
            sql = path.read_text(encoding="utf-8")
            with pg._lock, pg._conn.transaction(), pg._conn.cursor() as cur:
                cur.execute(sql)
                cur.execute(
                    "INSERT INTO schema_migrations (filename) VALUES (%s)",
                    (path.name,),
                )
            done.append(path.name)
        return done
    finally:
        pg.close()
