"""In-memory workspace with real profile/project isolation filters.

Every read path requires an acting profile_id; cross-profile access raises
IsolationError (not a silent empty result that could leak existence via timing
in later layers — we still raise).
"""

from __future__ import annotations

from uuid import UUID, uuid4

from double_miroir.domain.entities import (
    Account,
    Conversation,
    Message,
    MessageRole,
    Profile,
    Project,
)
from double_miroir.domain.errors import IsolationError, NotFoundError


def _stable_thread_order(messages: list[Message]) -> list[Message]:
    """Order by each run's user-message time so late assistants stay with their turn."""
    by_id = {m.id: m for m in messages}
    run_user_time: dict[UUID, object] = {}
    for msg in messages:
        if msg.role is MessageRole.USER and msg.run_id is not None:
            run_user_time[msg.run_id] = msg.created_at

    def sort_key(msg: Message) -> tuple:
        if msg.run_id and msg.run_id in run_user_time:
            anchor = run_user_time[msg.run_id]
        else:
            anchor = msg.created_at
        role_rank = 0 if msg.role is MessageRole.USER else 1
        return (anchor, role_rank, msg.created_at, str(msg.id))

    del by_id
    return sorted(messages, key=sort_key)


class WorkspaceStore:
    """Process-local isolated store for accounts, profiles, projects, messages."""

    def __init__(self, chat_store: object | None = None) -> None:
        self.chat_store = chat_store
        self._accounts: dict[UUID, Account] = {}
        self._profiles: dict[UUID, Profile] = {}
        self._projects: dict[UUID, Project] = {}
        # project_id -> set of member profile ids (owner always included)
        self._project_members: dict[UUID, set[UUID]] = {}
        self._conversations: dict[UUID, Conversation] = {}
        self._messages: dict[UUID, list[Message]] = {}  # conversation_id -> messages

    # --- accounts / profiles -------------------------------------------------

    def create_account(self, email: str) -> Account:
        account = Account(email=email.strip().lower())
        if self.chat_store is not None and hasattr(self.chat_store, "ensure_account_row"):
            account = self.chat_store.ensure_account_row(account)
        elif self.chat_store is not None and hasattr(self.chat_store, "upsert_account"):
            # Fallback: empty hash — not loginable via auth (get_account_by_email
            # rejects missing password) but satisfies FK for bootstrap paths.
            account = self.chat_store.upsert_account(
                account, password_hash="", is_admin=False
            )
        self._accounts[account.id] = account
        return account

    def create_profile(
        self,
        *,
        account_id: UUID,
        display_name: str,
        instructions: str = "",
    ) -> Profile:
        if account_id not in self._accounts:
            # Warm from durable store when compose injected PostgresChatStore.
            if self.chat_store is not None:
                account = self.chat_store.get_account(account_id)
                if account is not None:
                    self._accounts[account.id] = account
        if account_id not in self._accounts:
            raise NotFoundError(f"Unknown account {account_id}")
        profile = Profile(
            account_id=account_id,
            display_name=display_name,
            instructions=instructions,
            instructions_version=f"profile:{uuid4().hex[:8]}",
        )
        if self.chat_store is not None and hasattr(self.chat_store, "upsert_profile"):
            profile = self.chat_store.upsert_profile(profile)
        self._profiles[profile.id] = profile
        return profile

    def get_profile(self, profile_id: UUID) -> Profile:
        if profile_id in self._profiles:
            return self._profiles[profile_id]
        if self.chat_store is not None:
            profile = self.chat_store.get_profile(profile_id)
            if profile is not None:
                self._profiles[profile.id] = profile
                account = self.chat_store.get_account(profile.account_id)
                if account is not None:
                    self._accounts[account.id] = account
                return profile
        raise NotFoundError(f"Unknown profile {profile_id}")

    def ensure_account_profile(self, account: Account, profile: Profile) -> None:
        """Register an auth-created account/profile into the workspace ACL store."""
        self._accounts[account.id] = account
        self._profiles[profile.id] = profile
        if self.chat_store is not None:
            # Auth already persisted account/profile; keep workspace cache warm.
            loaded = self.chat_store.get_profile(profile.id)
            if loaded is not None:
                self._profiles[loaded.id] = loaded

    # --- projects ------------------------------------------------------------

    def create_project(
        self,
        *,
        owner_profile_id: UUID,
        name: str,
        instructions: str = "",
        memory_policy: str = "inherit",
        source_url: str = "",
    ) -> Project:
        self.get_profile(owner_profile_id)
        policy = memory_policy if memory_policy in {"inherit", "project", "off"} else "inherit"
        project = Project(
            owner_profile_id=owner_profile_id,
            name=name,
            instructions=instructions,
            instructions_version=f"project:{uuid4().hex[:8]}",
            memory_policy=policy,
            source_url=source_url or "",
            source_url_version=1 if source_url else 0,
        )
        self._projects[project.id] = project
        self._project_members[project.id] = {owner_profile_id}
        if self.chat_store is not None:
            self.chat_store.upsert_project(project)
        return project

    def update_project(
        self,
        project_id: UUID,
        *,
        actor: UUID,
        name: str | None = None,
        instructions: str | None = None,
        memory_policy: str | None = None,
        source_url: str | None = None,
    ) -> Project:
        project = self._require_project_access(project_id, actor)
        if project.owner_profile_id != actor:
            raise IsolationError("Only the project owner can update the project")
        if name is not None:
            project.name = name
        if instructions is not None:
            project.instructions = instructions
            project.instructions_version = f"project:{uuid4().hex[:8]}"
        if memory_policy is not None:
            if memory_policy not in {"inherit", "project", "off"}:
                from double_miroir.domain.errors import DomainError

                raise DomainError(f"Invalid memory_policy '{memory_policy}'")
            project.memory_policy = memory_policy
        if source_url is not None and source_url != project.source_url:
            project.source_url = source_url
            project.source_url_version = int(project.source_url_version or 0) + 1
        from datetime import datetime, timezone

        project.updated_at = datetime.now(timezone.utc)
        self._projects[project.id] = project
        if self.chat_store is not None:
            self.chat_store.upsert_project(project)
        return project

    def add_project_member(self, project_id: UUID, profile_id: UUID, *, actor: UUID) -> None:
        project = self._require_project_access(project_id, actor)
        if project.owner_profile_id != actor:
            raise IsolationError("Only the project owner can add members")
        self.get_profile(profile_id)
        self._project_members[project_id].add(profile_id)

    def get_project(self, project_id: UUID, *, actor: UUID) -> Project:
        return self._require_project_access(project_id, actor)

    def list_projects(self, *, actor: UUID) -> list[Project]:
        self.get_profile(actor)
        if self.chat_store is not None:
            for project in self.chat_store.list_projects_for(actor):
                self._projects[project.id] = project
                members = self._project_members.setdefault(project.id, set())
                members.add(actor)
                members.add(project.owner_profile_id)
        out: list[Project] = []
        for project_id, members in self._project_members.items():
            if actor in members:
                out.append(self._projects[project_id])
        return out

    # --- conversations / messages --------------------------------------------

    def create_conversation(
        self,
        *,
        profile_id: UUID,
        project_id: UUID | None = None,
        title: str = "",
        temporary: bool = False,
    ) -> Conversation:
        self.get_profile(profile_id)
        if project_id is not None:
            self._require_project_access(project_id, profile_id)
        conv = Conversation(
            profile_id=profile_id,
            project_id=project_id,
            title=title,
            temporary=temporary,
        )
        self._conversations[conv.id] = conv
        self._messages[conv.id] = []
        if self.chat_store is not None:
            self.chat_store.upsert_conversation(conv)
        return conv

    def get_conversation(self, conversation_id: UUID, *, actor: UUID) -> Conversation:
        conv = self._conversations.get(conversation_id)
        if self.chat_store is not None:
            conv = self.chat_store.get_conversation(conversation_id)
            if conv is not None:
                self._conversations[conv.id] = conv
                if conv.id not in self._messages:
                    self._messages[conv.id] = self.chat_store.list_messages(conv.id)
        if conv is None:
            raise NotFoundError(f"Unknown conversation {conversation_id}")
        if conv.profile_id != actor and conv.project_id is None:
            raise IsolationError("Conversation belongs to another profile")
        # Even the author of a conversation may have left its project.
        if conv.project_id is not None:
            self._require_project_access(conv.project_id, actor)
        return conv

    def list_conversations(self, *, actor: UUID, include_archived: bool = False) -> list[Conversation]:
        self.get_profile(actor)
        if self.chat_store is not None:
            for conv in self.chat_store.list_conversations_for(actor):
                self._conversations[conv.id] = conv
        result: list[Conversation] = []
        for conv in self._conversations.values():
            if conv.archived and not include_archived:
                continue
            if conv.profile_id == actor:
                result.append(conv)
                continue
            if conv.project_id and actor in self._project_members.get(conv.project_id, set()):
                result.append(conv)
        return result

    def append_message(
        self,
        *,
        conversation_id: UUID,
        actor: UUID,
        role: MessageRole,
        content: str,
        untrusted: bool = False,
        run_id: UUID | None = None,
        run_event_seq: int | None = None,
        artifact_refs: list | None = None,
        parent_message_id: UUID | None = None,
        supersedes_message_id: UUID | None = None,
        lineage_kind: str = "",
        hidden: bool = False,
        citation_refs: list | None = None,
    ) -> Message:
        conv = self.get_conversation(conversation_id, actor=actor)
        msg = Message(
            conversation_id=conv.id,
            profile_id=actor if role is MessageRole.USER else conv.profile_id,
            role=role,
            content=content,
            untrusted=untrusted,
            run_id=run_id,
            run_event_seq=run_event_seq,
            artifact_refs=list(artifact_refs or []),
            parent_message_id=parent_message_id,
            supersedes_message_id=supersedes_message_id,
            lineage_kind=lineage_kind or "",
            hidden=hidden,
            citation_refs=list(citation_refs or []),
        )
        self._messages.setdefault(conv.id, []).append(msg)
        if self.chat_store is not None:
            self.chat_store.append_message(msg)
        return msg

    def list_messages(
        self,
        conversation_id: UUID,
        *,
        actor: UUID,
        include_hidden: bool = False,
    ) -> list[Message]:
        self.get_conversation(conversation_id, actor=actor)
        if self.chat_store is not None:
            self._messages[conversation_id] = self.chat_store.list_messages(conversation_id)
        rows = list(self._messages.get(conversation_id, []))
        if not include_hidden:
            rows = [m for m in rows if not m.hidden]
        return _stable_thread_order(rows)

    def hide_from(
        self,
        conversation_id: UUID,
        *,
        actor: UUID,
        after_message_id: UUID,
        include_anchor: bool = True,
    ) -> list[Message]:
        """Hide the anchor message and every later message (edit branch cut)."""
        self.get_conversation(conversation_id, actor=actor)
        msgs = list(self._messages.get(conversation_id, []))
        if self.chat_store is not None:
            msgs = self.chat_store.list_messages(conversation_id)
            self._messages[conversation_id] = msgs
        ordered = _stable_thread_order(msgs)
        idx = next((i for i, m in enumerate(ordered) if m.id == after_message_id), None)
        if idx is None:
            raise NotFoundError(f"Unknown message {after_message_id}")
        start = idx if include_anchor else idx + 1
        hidden: list[Message] = []
        for m in ordered[start:]:
            updated = m.model_copy(update={"hidden": True})
            self.update_message(conversation_id, m.id, actor=actor, hidden=True)
            hidden.append(updated)
        return hidden

    def search_threads(
        self,
        *,
        actor: UUID,
        query: str,
        limit: int = 20,
    ) -> list[dict]:
        """Lexical search over conversation titles + message bodies (ACL-scoped)."""
        q = (query or "").strip().lower()
        if not q:
            return []
        hits: list[dict] = []
        for conv in self.list_conversations(actor=actor):
            title_hit = q in (conv.title or "").lower()
            matched_msgs: list[dict] = []
            for msg in self.list_messages(conv.id, actor=actor):
                if q in (msg.content or "").lower():
                    snippet = msg.content.strip().replace("\n", " ")
                    if len(snippet) > 160:
                        snippet = snippet[:157] + "…"
                    matched_msgs.append(
                        {
                            "message_id": str(msg.id),
                            "role": msg.role.value,
                            "snippet": snippet,
                            "created_at": msg.created_at.isoformat(),
                        }
                    )
            if title_hit or matched_msgs:
                hits.append(
                    {
                        "conversation_id": str(conv.id),
                        "title": conv.title,
                        "title_match": title_hit,
                        "project_id": str(conv.project_id) if conv.project_id else None,
                        "matches": matched_msgs[:5],
                        "match_count": len(matched_msgs) + (1 if title_hit else 0),
                    }
                )
            if len(hits) >= max(1, limit):
                break
        hits.sort(key=lambda h: h["match_count"], reverse=True)
        return hits[: max(0, limit)]

    def update_message(
        self,
        conversation_id: UUID,
        message_id: UUID,
        *,
        actor: UUID,
        **fields: object,
    ) -> Message:
        self.get_conversation(conversation_id, actor=actor)
        msgs = self._messages.get(conversation_id, [])
        for i, msg in enumerate(msgs):
            if msg.id == message_id:
                updated = msg.model_copy(update=fields)
                msgs[i] = updated
                if self.chat_store is not None:
                    self.chat_store.update_message(updated)
                return updated
        raise NotFoundError(f"Unknown message {message_id}")

    # --- internals -----------------------------------------------------------

    def _require_project_access(self, project_id: UUID, actor: UUID) -> Project:
        # A cached project is not evidence that its instructions, memory
        # policy, or membership are still valid in another server process.
        project = self._projects.get(project_id)
        if self.chat_store is not None:
            project = self.chat_store.get_project(project_id)
            if project is not None:
                self._projects[project.id] = project
                members = self._project_members.setdefault(project.id, set())
                members.add(project.owner_profile_id)
                if self.chat_store.is_project_member(project_id, actor):
                    members.add(actor)
            else:
                self._projects.pop(project_id, None)
        if project is None:
            raise NotFoundError(f"Unknown project {project_id}")
        members = self._project_members.get(project_id, set())
        if actor not in members and self.chat_store is not None:
            if self.chat_store.is_project_member(project_id, actor):
                members.add(actor)
                self._project_members[project_id] = members
        if self.chat_store is not None and actor != project.owner_profile_id and not self.chat_store.is_project_member(project_id,actor):
            raise IsolationError("Project access revoked")
        if actor not in members:
            raise IsolationError(
                f"Profile {actor} is not a member of project {project_id}"
            )
        return project
