"""PostgreSQL-backed chat persistence (accounts → messages, runs, journal).

Text chat works without pgvector. Process-local caches remain valid for the
lifetime of one `dm serve`; durable rows survive restart when DATABASE_URL is set.
"""

from __future__ import annotations

import json
import hashlib
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from double_miroir.adapters.persistence.postgres import Postgres
from double_miroir.domain.entities import (
    Account,
    ArtifactRef,
    Budget,
    Conversation,
    Message,
    MessageRole,
    Profile,
    Project,
    Run,
    RunEvent,
)
from double_miroir.domain.states import RunState


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class PostgresChatStore:
    """Thin CRUD over the reliability-critical chat tables."""

    def __init__(self, pg: Postgres) -> None:
        self.pg = pg
        self._lease_lock=threading.RLock()
        self._lease_connections={}

    # --- accounts / profiles / sessions -------------------------------------

    def create_auth_identity(
        self, account: Account, profile: Profile, *, password_hash: str, is_admin: bool
    ) -> tuple[Account, Profile]:
        """Create a new identity atomically; an email race cannot reset a password."""
        from double_miroir.domain.errors import DomainError

        with self.pg._lock, self.pg._conn.transaction(), self.pg._conn.cursor() as cur:
            cur.execute(
                """INSERT INTO accounts (id, email, password_hash, password_algo, is_admin)
                   VALUES (%s, %s, %s, 'scrypt', %s)
                   ON CONFLICT (email) DO NOTHING RETURNING id""",
                (str(account.id), account.email, password_hash, is_admin),
            )
            if cur.fetchone() is None:
                raise DomainError("email already registered")
            cur.execute(
                """INSERT INTO profiles
                   (id, account_id, display_name, instructions, instructions_version, generation_ceiling)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (str(profile.id), str(account.id), profile.display_name, profile.instructions,
                 profile.instructions_version, profile.generation_ceiling),
            )
        return account, profile

    def upsert_account(
        self,
        account: Account,
        *,
        password_hash: str,
        is_admin: bool = False,
    ) -> Account:
        rows = self.pg.fetchall(
            "SELECT id FROM accounts WHERE email = %s",
            (account.email.strip().lower(),),
        )
        if rows:
            account_id = UUID(str(rows[0][0]))
            self.pg.execute(
                """
                UPDATE accounts SET
                  password_hash = %s,
                  password_algo = 'scrypt',
                  is_admin = %s,
                  updated_at = now()
                WHERE id = %s
                """,
                (password_hash, is_admin, str(account_id)),
            )
            return Account(id=account_id, email=account.email.strip().lower(), created_at=account.created_at)
        self.pg.execute(
            """
            INSERT INTO accounts (id, email, password_hash, password_algo, is_admin)
            VALUES (%s, %s, %s, 'scrypt', %s)
            """,
            (str(account.id), account.email.strip().lower(), password_hash, is_admin),
        )
        return account

    def ensure_account_row(self, account: Account) -> Account:
        """Insert account by email if absent — never overwrite an existing password.

        Used by workspace ``bootstrap_profile`` so conversations/projects can
        FK to a durable profile under PostgreSQL without going through auth
        register (which requires a password).
        """
        email = account.email.strip().lower()
        rows = self.pg.fetchall(
            "SELECT id, email, created_at FROM accounts WHERE email = %s",
            (email,),
        )
        if rows:
            row = rows[0]
            return Account(id=UUID(str(row[0])), email=str(row[1]), created_at=row[2])
        self.pg.execute(
            """
            INSERT INTO accounts (id, email)
            VALUES (%s, %s)
            ON CONFLICT (email) DO NOTHING
            """,
            (str(account.id), email),
        )
        again = self.pg.fetchall(
            "SELECT id, email, created_at FROM accounts WHERE email = %s",
            (email,),
        )
        if again:
            row = again[0]
            return Account(id=UUID(str(row[0])), email=str(row[1]), created_at=row[2])
        return account

    def get_account_by_email(self, email: str) -> tuple[Account, str, bool] | None:
        rows = self.pg.fetchall(
            """
            SELECT id, email, password_hash, COALESCE(is_admin, false), created_at
            FROM accounts WHERE email = %s
            """,
            (email.strip().lower(),),
        )
        if not rows:
            return None
        row = rows[0]
        if not row[2]:
            return None
        account = Account(id=UUID(str(row[0])), email=str(row[1]), created_at=row[4])
        return account, str(row[2]), bool(row[3])

    def get_account(self, account_id: UUID) -> Account | None:
        rows = self.pg.fetchall(
            "SELECT id, email, created_at FROM accounts WHERE id = %s",
            (str(account_id),),
        )
        if not rows:
            return None
        row = rows[0]
        return Account(id=UUID(str(row[0])), email=str(row[1]), created_at=row[2])

    def upsert_profile(self, profile: Profile) -> Profile:
        existing = self.pg.fetchall(
            "SELECT id FROM profiles WHERE account_id = %s LIMIT 1",
            (str(profile.account_id),),
        )
        if existing:
            profile_id = UUID(str(existing[0][0]))
            self.pg.execute(
                """
                UPDATE profiles SET
                  display_name = %s,
                  instructions = COALESCE(%s, instructions),
                  instructions_version = COALESCE(%s, instructions_version),
                  generation_ceiling = COALESCE(%s, generation_ceiling)
                WHERE id = %s
                """,
                (
                    profile.display_name,
                    profile.instructions,
                    profile.instructions_version,
                    getattr(profile, "generation_ceiling", "auto") or "auto",
                    str(profile_id),
                ),
            )
            return profile.model_copy(update={"id": profile_id})
        self.pg.execute(
            """
            INSERT INTO profiles (
              id, account_id, display_name, instructions, instructions_version,
              generation_ceiling
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
              display_name = EXCLUDED.display_name,
              instructions = EXCLUDED.instructions,
              instructions_version = EXCLUDED.instructions_version,
              generation_ceiling = EXCLUDED.generation_ceiling
            """,
            (
                str(profile.id),
                str(profile.account_id),
                profile.display_name,
                profile.instructions,
                profile.instructions_version,
                getattr(profile, "generation_ceiling", "auto") or "auto",
            ),
        )
        return profile

    def get_profile(self, profile_id: UUID) -> Profile | None:
        rows = self.pg.fetchall(
            """
            SELECT id, account_id, display_name,
                   COALESCE(instructions, ''), COALESCE(instructions_version, 'profile:1'),
                   created_at,
                   COALESCE(generation_ceiling, 'auto')
            FROM profiles WHERE id = %s
            """,
            (str(profile_id),),
        )
        if not rows:
            return None
        row = rows[0]
        return Profile(
            id=UUID(str(row[0])),
            account_id=UUID(str(row[1])),
            display_name=str(row[2]),
            instructions=str(row[3]),
            instructions_version=str(row[4]),
            created_at=row[5],
            generation_ceiling=str(row[6] if len(row) > 6 else "auto") or "auto",
        )

    def get_profile_for_account(self, account_id: UUID) -> Profile | None:
        rows = self.pg.fetchall(
            """
            SELECT id, account_id, display_name,
                   COALESCE(instructions, ''), COALESCE(instructions_version, 'profile:1'),
                   created_at,
                   COALESCE(generation_ceiling, 'auto')
            FROM profiles WHERE account_id = %s LIMIT 1
            """,
            (str(account_id),),
        )
        if not rows:
            return None
        row = rows[0]
        return Profile(
            id=UUID(str(row[0])),
            account_id=UUID(str(row[1])),
            display_name=str(row[2]),
            instructions=str(row[3]),
            instructions_version=str(row[4]),
            created_at=row[5],
            generation_ceiling=str(row[6] if len(row) > 6 else "auto") or "auto",
        )

    def update_profile_instructions(self, profile_id: UUID, instructions: str, version: str) -> None:
        self.pg.execute(
            """
            UPDATE profiles SET instructions = %s, instructions_version = %s
            WHERE id = %s
            """,
            (instructions, version, str(profile_id)),
        )

    def save_session(
        self,
        *,
        session_id: UUID,
        account_id: UUID,
        profile_id: UUID,
        token_hash: str,
        created_at: datetime,
        expires_at: datetime,
        revoked_at: datetime | None = None,
    ) -> None:
        self.pg.execute(
            """
            INSERT INTO auth_sessions (
              id, account_id, profile_id, token_hash, created_at, expires_at, revoked_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
              revoked_at = EXCLUDED.revoked_at,
              expires_at = EXCLUDED.expires_at
            """,
            (
                str(session_id),
                str(account_id),
                str(profile_id),
                token_hash,
                created_at,
                expires_at,
                revoked_at,
            ),
        )

    def get_session_by_token_hash(self, token_hash: str) -> dict[str, Any] | None:
        rows = self.pg.fetchall(
            """
            SELECT id, account_id, profile_id, token_hash, created_at, expires_at, revoked_at
            FROM auth_sessions WHERE token_hash = %s
            """,
            (token_hash,),
        )
        if not rows:
            return None
        row = rows[0]
        return {
            "id": UUID(str(row[0])),
            "account_id": UUID(str(row[1])),
            "profile_id": UUID(str(row[2])),
            "token_hash": str(row[3]),
            "created_at": row[4],
            "expires_at": row[5],
            "revoked_at": row[6],
        }

    def revoke_session(self, token_hash: str) -> None:
        self.pg.execute(
            "UPDATE auth_sessions SET revoked_at = now() WHERE token_hash = %s",
            (token_hash,),
        )

    # --- projects / conversations / messages --------------------------------

    def upsert_project(self, project: Project) -> None:
        self.pg.execute(
            """
            INSERT INTO projects (
              id, owner_profile_id, name, instructions, instructions_version,
              memory_policy, source_url, source_url_version, created_at, updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
              name = EXCLUDED.name,
              instructions = EXCLUDED.instructions,
              instructions_version = EXCLUDED.instructions_version,
              memory_policy = EXCLUDED.memory_policy,
              source_url = EXCLUDED.source_url,
              source_url_version = EXCLUDED.source_url_version,
              updated_at = EXCLUDED.updated_at
            """,
            (
                str(project.id),
                str(project.owner_profile_id),
                project.name,
                project.instructions,
                project.instructions_version,
                getattr(project, "memory_policy", "inherit") or "inherit",
                getattr(project, "source_url", "") or "",
                int(getattr(project, "source_url_version", 0) or 0),
                project.created_at,
                getattr(project, "updated_at", project.created_at),
            ),
        )
        self.pg.execute(
            """
            INSERT INTO project_members (project_id, profile_id)
            VALUES (%s, %s)
            ON CONFLICT DO NOTHING
            """,
            (str(project.id), str(project.owner_profile_id)),
        )

    def list_projects_for(self, profile_id: UUID) -> list[Project]:
        rows = self.pg.fetchall(
            """
            SELECT p.id, p.owner_profile_id, p.name, p.instructions,
                   COALESCE(p.instructions_version, 'project:1'), p.created_at,
                   COALESCE(p.memory_policy, 'inherit'),
                   COALESCE(p.source_url, ''),
                   COALESCE(p.source_url_version, 0),
                   COALESCE(p.updated_at, p.created_at)
            FROM projects p
            JOIN project_members m ON m.project_id = p.id
            WHERE m.profile_id = %s
            ORDER BY p.created_at ASC
            """,
            (str(profile_id),),
        )
        return [
            Project(
                id=UUID(str(r[0])),
                owner_profile_id=UUID(str(r[1])),
                name=str(r[2]),
                instructions=str(r[3] or ""),
                instructions_version=str(r[4]),
                created_at=r[5],
                memory_policy=str(r[6] or "inherit"),
                source_url=str(r[7] or ""),
                source_url_version=int(r[8] or 0),
                updated_at=r[9],
            )
            for r in rows
        ]

    def get_project(self, project_id: UUID) -> Project | None:
        rows = self.pg.fetchall(
            """
            SELECT id, owner_profile_id, name, instructions,
                   COALESCE(instructions_version, 'project:1'), created_at,
                   COALESCE(memory_policy, 'inherit'),
                   COALESCE(source_url, ''),
                   COALESCE(source_url_version, 0),
                   COALESCE(updated_at, created_at)
            FROM projects WHERE id = %s
            """,
            (str(project_id),),
        )
        if not rows:
            return None
        r = rows[0]
        return Project(
            id=UUID(str(r[0])),
            owner_profile_id=UUID(str(r[1])),
            name=str(r[2]),
            instructions=str(r[3] or ""),
            instructions_version=str(r[4]),
            created_at=r[5],
            memory_policy=str(r[6] or "inherit"),
            source_url=str(r[7] or ""),
            source_url_version=int(r[8] or 0),
            updated_at=r[9],
        )

    def is_project_member(self, project_id: UUID, profile_id: UUID) -> bool:
        rows = self.pg.fetchall(
            "SELECT 1 FROM project_members WHERE project_id = %s AND profile_id = %s",
            (str(project_id), str(profile_id)),
        )
        return bool(rows)

    def upsert_conversation(self, conv: Conversation) -> None:
        self.pg.execute(
            """
            INSERT INTO conversations (
              id, project_id, profile_id, title, temporary, created_at,
              generation_ceiling
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
              title = EXCLUDED.title,
              temporary = EXCLUDED.temporary,
              generation_ceiling = EXCLUDED.generation_ceiling
            """,
            (
                str(conv.id),
                str(conv.project_id) if conv.project_id else None,
                str(conv.profile_id),
                conv.title,
                conv.temporary,
                conv.created_at,
                getattr(conv, "generation_ceiling", "") or "",
            ),
        )

    def get_conversation(self, conversation_id: UUID) -> Conversation | None:
        rows = self.pg.fetchall(
            """
            SELECT id, project_id, profile_id, title, temporary, created_at,
                   COALESCE(generation_ceiling, ''), archived, lifecycle_revision
            FROM conversations WHERE id = %s
            """,
            (str(conversation_id),),
        )
        if not rows:
            return None
        r = rows[0]
        return Conversation(
            id=UUID(str(r[0])),
            project_id=UUID(str(r[1])) if r[1] else None,
            profile_id=UUID(str(r[2])),
            title=str(r[3] or ""),
            temporary=bool(r[4]),
            created_at=r[5],
            generation_ceiling=str(r[6] if len(r) > 6 else "") or "",
                archived=bool(r[7]), lifecycle_revision=int(r[8]),
        )

    def list_conversations_for(self, profile_id: UUID) -> list[Conversation]:
        rows = self.pg.fetchall(
            """
            SELECT id, project_id, profile_id, title, temporary, created_at,
                   COALESCE(generation_ceiling, ''), archived, lifecycle_revision
            FROM conversations
            WHERE profile_id = %s
            ORDER BY created_at DESC
            """,
            (str(profile_id),),
        )
        return [
            Conversation(
                id=UUID(str(r[0])),
                project_id=UUID(str(r[1])) if r[1] else None,
                profile_id=UUID(str(r[2])),
                title=str(r[3] or ""),
                temporary=bool(r[4]),
                created_at=r[5],
                generation_ceiling=str(r[6] if len(r) > 6 else "") or "",
                archived=bool(r[7]), lifecycle_revision=int(r[8]),
            )
            for r in rows
        ]

    def append_message(self, msg: Message) -> None:
        refs = [r.model_dump(mode="json") for r in msg.artifact_refs]
        cites = list(msg.citation_refs or [])
        self.pg.execute(
            """
            INSERT INTO messages (
              id, conversation_id, profile_id, role, content, untrusted,
              run_id, run_event_seq, artifact_refs, created_at,
              parent_message_id, supersedes_message_id, lineage_kind, hidden, citation_refs
            ) VALUES (
              %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s,
              %s, %s, %s, %s, %s::jsonb
            )
            ON CONFLICT (id) DO UPDATE SET
              content = EXCLUDED.content,
              run_id = EXCLUDED.run_id,
              run_event_seq = EXCLUDED.run_event_seq,
              artifact_refs = EXCLUDED.artifact_refs,
              parent_message_id = EXCLUDED.parent_message_id,
              supersedes_message_id = EXCLUDED.supersedes_message_id,
              lineage_kind = EXCLUDED.lineage_kind,
              hidden = EXCLUDED.hidden,
              citation_refs = EXCLUDED.citation_refs
            """,
            (
                str(msg.id),
                str(msg.conversation_id),
                str(msg.profile_id),
                msg.role.value,
                msg.content,
                msg.untrusted,
                str(msg.run_id) if msg.run_id else None,
                msg.run_event_seq,
                json.dumps(refs),
                msg.created_at,
                str(msg.parent_message_id) if msg.parent_message_id else None,
                str(msg.supersedes_message_id) if msg.supersedes_message_id else None,
                msg.lineage_kind or "",
                bool(msg.hidden),
                json.dumps(cites),
            ),
        )

    def update_message(self, msg: Message) -> None:
        self.append_message(msg)

    def list_messages(self, conversation_id: UUID) -> list[Message]:
        rows = self.pg.fetchall(
            """
            SELECT id, conversation_id, profile_id, role, content, untrusted,
                   run_id, run_event_seq, COALESCE(artifact_refs, '[]'::jsonb), created_at,
                   parent_message_id, supersedes_message_id,
                   COALESCE(lineage_kind, ''), COALESCE(hidden, false),
                   COALESCE(citation_refs, '[]'::jsonb)
            FROM messages WHERE conversation_id = %s
            ORDER BY created_at ASC, id ASC
            """,
            (str(conversation_id),),
        )
        out: list[Message] = []
        for r in rows:
            refs_raw = r[8] if isinstance(r[8], list) else json.loads(r[8] or "[]")
            refs = [ArtifactRef.model_validate(x) for x in refs_raw]
            cites_raw = r[14] if isinstance(r[14], list) else json.loads(r[14] or "[]")
            out.append(
                Message(
                    id=UUID(str(r[0])),
                    conversation_id=UUID(str(r[1])),
                    profile_id=UUID(str(r[2])),
                    role=MessageRole(str(r[3])),
                    content=str(r[4]),
                    untrusted=bool(r[5]),
                    run_id=UUID(str(r[6])) if r[6] else None,
                    run_event_seq=int(r[7]) if r[7] is not None else None,
                    artifact_refs=refs,
                    created_at=r[9],
                    parent_message_id=UUID(str(r[10])) if r[10] else None,
                    supersedes_message_id=UUID(str(r[11])) if r[11] else None,
                    lineage_kind=str(r[12] or ""),
                    hidden=bool(r[13]),
                    citation_refs=list(cites_raw or []),
                )
            )
        return out

    # --- runs / events / leases / idempotency --------------------------------

    def upsert_run(self, run: Run) -> None:
        self.pg.upsert_run(run)

    def get_run(self, run_id: UUID) -> Run | None:
        rows = self.pg.fetchall(
            """
            SELECT id, conversation_id, profile_id, project_id, state, goal,
                   budget, checkpoint_id, cancel_requested,
                   provider, model, prompt_package_id, instruction_versions,
                   user_message_id, assistant_message_id, created_at, updated_at
            FROM runs WHERE id = %s
            """,
            (str(run_id),),
        )
        if not rows:
            return None
        r = rows[0]
        budget_raw = r[6] if isinstance(r[6], dict) else json.loads(r[6] or "{}")
        versions = r[12] if isinstance(r[12], dict) else json.loads(r[12] or "{}")
        return Run(
            id=UUID(str(r[0])),
            conversation_id=UUID(str(r[1])),
            profile_id=UUID(str(r[2])),
            project_id=UUID(str(r[3])) if r[3] else None,
            state=RunState(str(r[4])),
            goal=str(r[5] or ""),
            budget=Budget.model_validate(budget_raw),
            checkpoint_id=r[7],
            cancel_requested=bool(r[8]),
            provider=r[9],
            model=r[10],
            prompt_package_id=UUID(str(r[11])) if r[11] else None,
            instruction_versions=dict(versions or {}),
            user_message_id=UUID(str(r[13])) if r[13] else None,
            assistant_message_id=UUID(str(r[14])) if r[14] else None,
            created_at=r[15],
            updated_at=r[16],
        )

    def request_run_cancel(self,run_id: UUID) -> None:
        self.pg.execute("UPDATE runs SET cancel_requested=true,updated_at=now() WHERE id=%s",(str(run_id),))

    def save_run_checkpoint(self, checkpoint) -> None:
        self.pg.execute(
            "INSERT INTO run_checkpoints(id,run_id,snapshot) VALUES(%s,%s,%s::jsonb) ON CONFLICT(id) DO NOTHING",
            (checkpoint.id,str(checkpoint.run_id),checkpoint.model_dump_json()))

    def get_run_checkpoint(self, checkpoint_id: str):
        from double_miroir.app.run.checkpoint import Checkpoint
        rows=self.pg.fetchall("SELECT snapshot FROM run_checkpoints WHERE id=%s",(checkpoint_id,))
        if not rows:
            return None
        raw=rows[0][0]
        return Checkpoint.model_validate(raw if isinstance(raw,dict) else json.loads(raw))

    def next_event_seq(self, run_id: UUID) -> int:
        """Peek next seq (tests / diagnostics). Prefer ``append_event`` for writes."""
        with self.pg._lock:
            try:
                with self.pg._conn.cursor() as cur:
                    cur.execute(
                        "SELECT id FROM runs WHERE id = %s FOR UPDATE",
                        (str(run_id),),
                    )
                    cur.execute(
                        "SELECT COALESCE(MAX(seq), 0) + 1 FROM run_events WHERE run_id = %s",
                        (str(run_id),),
                    )
                    seq = int(cur.fetchone()[0])
                self.pg._conn.commit()
            except Exception:
                self.pg._conn.rollback()
                raise
        return seq

    def append_event(self, event: RunEvent) -> RunEvent:
        """Allocate seq + insert in one transaction (cross-process safe).

        ``next_event_seq`` alone then insert raced when two compositions shared
        the same DATABASE_URL (UniqueViolation on ``run_events_run_id_seq_key``).
        """
        with self.pg._lock:
            try:
                with self.pg._conn.cursor() as cur:
                    cur.execute(
                        "SELECT id FROM runs WHERE id = %s FOR UPDATE",
                        (str(event.run_id),),
                    )
                    cur.execute(
                        "SELECT COALESCE(MAX(seq), 0) + 1 FROM run_events WHERE run_id = %s",
                        (str(event.run_id),),
                    )
                    seq = int(cur.fetchone()[0])
                    cur.execute(
                        """
                        INSERT INTO run_events (
                          id, run_id, seq, event_type, state, payload, created_at
                        ) VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s)
                        """,
                        (
                            str(event.id),
                            str(event.run_id),
                            seq,
                            event.event_type,
                            event.state.value if event.state else None,
                            json.dumps(event.payload),
                            event.created_at,
                        ),
                    )
                self.pg._conn.commit()
            except Exception:
                self.pg._conn.rollback()
                raise
        return event.model_copy(update={"seq": seq})

    def list_events(self, run_id: UUID) -> list[RunEvent]:
        return self.pg.list_events(run_id)

    @contextmanager
    def command_lock(self,key):
        """Serialize command admission across independent HTTP processes."""
        conn=self.pg._psycopg.connect(self.pg.dsn,autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_lock(%s)",(self._lock_key("command:"+key),))
            yield
        finally:
            conn.close()

    @staticmethod
    def _lock_key(run_id):
        return int.from_bytes(hashlib.sha256(str(run_id).encode()).digest()[:8],"big",signed=True)

    def try_acquire_lease(self, run_id: UUID, owner: str, *, ttl_seconds: int = 120) -> bool:
        """Session-owned exclusion, not an expiring timer during a long model call.

        Dedicated connection; a process death releases its advisory lock. No
        reentrant acquisition on the same connection. TTL retained for API compatibility.
        """
        with self._lease_lock:
            if run_id in self._lease_connections:
                return False
            conn=self.pg._psycopg.connect(self.pg.dsn,autocommit=True)
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT pg_try_advisory_lock(%s)",(self._lock_key(run_id),))
                    acquired=bool(cur.fetchone()[0])
                if not acquired:
                    conn.close()
                    return False
                self._lease_connections[run_id]=(owner,conn)
                return True
            except Exception:
                conn.close()
                raise

    def assert_lease(self,run_id,owner):
        from double_miroir.domain.errors import PolicyDeniedError
        with self._lease_lock:
            entry=self._lease_connections.get(run_id)
            if not entry or entry[0]!=owner:
                raise PolicyDeniedError("run execution ownership lost")
            try:
                with entry[1].cursor() as cur:
                    cur.execute("SELECT 1")
                    cur.fetchone()
            except Exception as exc:
                raise PolicyDeniedError("run execution ownership lost") from exc

    def release_lease(self, run_id: UUID, owner: str) -> None:
        with self._lease_lock:
            entry=self._lease_connections.get(run_id)
            if entry is not None and entry[0]==owner:
                self._lease_connections.pop(run_id,None)
                entry[1].close()

    def get_command(self, idempotency_key: str) -> dict[str, Any] | None:
        rows = self.pg.fetchall(
            """
            SELECT idempotency_key, conversation_id, profile_id, run_id,
                   user_message_id, provider, content_hash, parent_run_id
            FROM message_commands WHERE idempotency_key = %s
            """,
            (idempotency_key,),
        )
        if not rows:
            return None
        r = rows[0]
        return {
            "idempotency_key": r[0],
            "conversation_id": UUID(str(r[1])),
            "profile_id": UUID(str(r[2])),
            "run_id": UUID(str(r[3])),
            "user_message_id": UUID(str(r[4])),
            "provider": r[5],
            "content_hash": r[6],
            "parent_run_id": UUID(str(r[7])) if r[7] else None,
        }

    def save_command(
        self,
        *,
        idempotency_key: str,
        conversation_id: UUID,
        profile_id: UUID,
        run_id: UUID,
        user_message_id: UUID,
        provider: str,
        content_hash: str,
        parent_run_id: UUID | None = None,
    ) -> None:
        self.pg.execute(
            """
            INSERT INTO message_commands (
              idempotency_key, conversation_id, profile_id, run_id,
              user_message_id, provider, content_hash, parent_run_id
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (idempotency_key) DO NOTHING
            """,
            (
                idempotency_key,
                str(conversation_id),
                str(profile_id),
                str(run_id),
                str(user_message_id),
                provider,
                content_hash,
                str(parent_run_id) if parent_run_id else None,
            ),
        )


class InMemoryCommandStore:
    """Idempotency map for tests / demos without PostgreSQL."""

    def __init__(self) -> None:
        self._items: dict[str, dict[str, Any]] = {}

    def get_command(self, idempotency_key: str) -> dict[str, Any] | None:
        return self._items.get(idempotency_key)

    def save_command(self, **kwargs: Any) -> None:
        key = kwargs["idempotency_key"]
        if key not in self._items:
            self._items[key] = dict(kwargs)
