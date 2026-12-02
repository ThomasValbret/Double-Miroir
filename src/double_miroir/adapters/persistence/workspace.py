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


class WorkspaceStore:
    """Process-local isolated store for accounts, profiles, projects, messages."""

    def __init__(self) -> None:
        self._accounts: dict[UUID, Account] = {}
        self._profiles: dict[UUID, Profile] = {}
        self._projects: dict[UUID, Project] = {}
        # project_id -> set of member profile ids (owner always included)
        self._project_members: dict[UUID, set[UUID]] = {}
        self._conversations: dict[UUID, Conversation] = {}
        self._messages: dict[UUID, list[Message]] = {}  # conversation_id -> messages

    # --- accounts / profiles -------------------------------------------------

    def create_account(self, email: str) -> Account:
        account = Account(email=email)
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
            raise NotFoundError(f"Unknown account {account_id}")
        profile = Profile(
            account_id=account_id,
            display_name=display_name,
            instructions=instructions,
            instructions_version=f"profile:{uuid4().hex[:8]}",
        )
        self._profiles[profile.id] = profile
        return profile

    def get_profile(self, profile_id: UUID) -> Profile:
        try:
            return self._profiles[profile_id]
        except KeyError as exc:
            raise NotFoundError(f"Unknown profile {profile_id}") from exc

    def ensure_account_profile(self, account: Account, profile: Profile) -> None:
        """Register an auth-created account/profile into the workspace ACL store."""
        self._accounts[account.id] = account
        self._profiles[profile.id] = profile

    # --- projects ------------------------------------------------------------

    def create_project(
        self,
        *,
        owner_profile_id: UUID,
        name: str,
        instructions: str = "",
    ) -> Project:
        self.get_profile(owner_profile_id)
        project = Project(
            owner_profile_id=owner_profile_id,
            name=name,
            instructions=instructions,
            instructions_version=f"project:{uuid4().hex[:8]}",
        )
        self._projects[project.id] = project
        self._project_members[project.id] = {owner_profile_id}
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
        return conv

    def get_conversation(self, conversation_id: UUID, *, actor: UUID) -> Conversation:
        conv = self._conversations.get(conversation_id)
        if conv is None:
            raise NotFoundError(f"Unknown conversation {conversation_id}")
        if conv.profile_id != actor:
            # Project-shared conversations: allow project members.
            if conv.project_id is None:
                raise IsolationError("Conversation belongs to another profile")
            self._require_project_access(conv.project_id, actor)
        return conv

    def list_conversations(self, *, actor: UUID) -> list[Conversation]:
        self.get_profile(actor)
        result: list[Conversation] = []
        for conv in self._conversations.values():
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
        )
        self._messages[conv.id].append(msg)
        return msg

    def list_messages(self, conversation_id: UUID, *, actor: UUID) -> list[Message]:
        self.get_conversation(conversation_id, actor=actor)
        return list(self._messages.get(conversation_id, []))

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
                return updated
        raise NotFoundError(f"Unknown message {message_id}")

    # --- internals -----------------------------------------------------------

    def _require_project_access(self, project_id: UUID, actor: UUID) -> Project:
        project = self._projects.get(project_id)
        if project is None:
            raise NotFoundError(f"Unknown project {project_id}")
        members = self._project_members.get(project_id, set())
        if actor not in members:
            raise IsolationError(
                f"Profile {actor} is not a member of project {project_id}"
            )
        return project
