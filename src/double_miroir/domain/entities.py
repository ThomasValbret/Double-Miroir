"""Minimal business entities from Architecture Tome 1."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from double_miroir.domain.states import RunState


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Account(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    email: str
    created_at: datetime = Field(default_factory=_utcnow)


class Profile(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    account_id: UUID
    display_name: str
    instructions: str = ""
    instructions_version: str = "profile:1"
    created_at: datetime = Field(default_factory=_utcnow)


class Project(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    owner_profile_id: UUID
    name: str
    instructions: str = ""
    instructions_version: str = "project:1"
    created_at: datetime = Field(default_factory=_utcnow)


class Conversation(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    project_id: UUID | None = None
    profile_id: UUID
    title: str = ""
    temporary: bool = False
    created_at: datetime = Field(default_factory=_utcnow)


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"
    TOOL = "tool"


class Message(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    conversation_id: UUID
    profile_id: UUID
    role: MessageRole
    content: str
    # Tool / retrieved content is untrusted — never elevates permissions.
    untrusted: bool = False
    # Link to the producing run and journal sequence (assistant / tool messages).
    run_id: UUID | None = None
    run_event_seq: int | None = None
    created_at: datetime = Field(default_factory=_utcnow)


class InstructionLayer(StrEnum):
    PLATFORM = "platform"
    PROVIDER = "provider"
    CONTRACT = "contract"
    PROJECT = "project"
    PROFILE = "profile"
    TASK = "task"
    HISTORY = "history"
    CURRENT = "current"


class InstructionVersion(BaseModel):
    """Versioned instruction blob retained on each run."""

    id: UUID = Field(default_factory=uuid4)
    layer: InstructionLayer
    version: str
    content: str
    untrusted: bool = False
    created_at: datetime = Field(default_factory=_utcnow)


class PromptPackage(BaseModel):
    """Compiled, versioned prompt package for one provider/model."""

    id: UUID = Field(default_factory=uuid4)
    provider: str
    model: str
    layers: list[InstructionVersion] = Field(default_factory=list)
    prompt_hash: str = ""
    created_at: datetime = Field(default_factory=_utcnow)


class Budget(BaseModel):
    """Hard limits for a run. Policy enforces; the model cannot raise them."""

    max_steps: int = 32
    max_cost_usd: float = 1.0
    max_duration_seconds: int = 600
    steps_used: int = 0
    cost_usd_used: float = 0.0
    started_at: datetime | None = None

    def remaining_steps(self) -> int:
        return max(0, self.max_steps - self.steps_used)

    def would_exceed(self, *, extra_cost: float = 0.0) -> bool:
        if self.steps_used + 1 > self.max_steps:
            return True
        if self.cost_usd_used + extra_cost > self.max_cost_usd:
            return True
        return False


class Run(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    conversation_id: UUID
    profile_id: UUID
    project_id: UUID | None = None
    state: RunState = RunState.INTAKE
    goal: str = ""
    budget: Budget = Field(default_factory=Budget)
    checkpoint_id: str | None = None
    cancel_requested: bool = False
    # Provider is locked for the lifetime of the run (failover uses a new run + portable checkpoint).
    provider: str | None = None
    model: str | None = None
    prompt_package_id: UUID | None = None
    instruction_versions: dict[str, str] = Field(default_factory=dict)
    user_message_id: UUID | None = None
    assistant_message_id: UUID | None = None
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class RunEvent(BaseModel):
    """Monotonic sequence journal entry for a run."""

    id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    seq: int
    event_type: str
    state: RunState | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_utcnow)


class Artifact(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    project_id: UUID | None = None
    conversation_id: UUID | None = None
    kind: str
    title: str
    created_at: datetime = Field(default_factory=_utcnow)


class ArtifactVersion(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    artifact_id: UUID
    version: int
    content_ref: str  # object-store handle (stub-friendly)
    created_at: datetime = Field(default_factory=_utcnow)


class MemoryKind(StrEnum):
    WORKING = "working"
    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    PROJECT = "project"
    PROCEDURAL = "procedural"


class MemoryItem(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    profile_id: UUID
    project_id: UUID | None = None
    kind: MemoryKind
    content: str
    explicit: bool = False  # vs inferred
    confidence: float = 1.0
    expires_at: datetime | None = None
    created_at: datetime = Field(default_factory=_utcnow)


class Source(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    uri: str
    title: str = ""
    retrieved_at: datetime = Field(default_factory=_utcnow)
    untrusted: bool = True


class SourceSpan(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    source_id: UUID
    start: int
    end: int
    text: str


class ToolGrant(BaseModel):
    """Policy-issued permission. Models cannot self-grant."""

    id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    tool_name: str
    scope: dict[str, Any] = Field(default_factory=dict)
    issued_by: str = "policy"
    created_at: datetime = Field(default_factory=_utcnow)


class ToolInvocation(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    tool_name: str
    tool_version: str = "0"
    input: dict[str, Any] = Field(default_factory=dict)
    # Observation content is untrusted data.
    output: dict[str, Any] | None = None
    untrusted_output: bool = True
    idempotency_key: str | None = None
    receipt_id: UUID | None = None
    created_at: datetime = Field(default_factory=_utcnow)


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class Approval(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    action_summary: str
    status: ApprovalStatus = ApprovalStatus.PENDING
    created_at: datetime = Field(default_factory=_utcnow)
    decided_at: datetime | None = None


class Environment(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    project_id: UUID | None = None
    name: str
    image_ref: str = ""
    created_at: datetime = Field(default_factory=_utcnow)


class ProviderReceipt(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    provider: str
    model: str
    prompt_hash: str
    usage: dict[str, Any] = Field(default_factory=dict)
    cost_usd: float = 0.0
    created_at: datetime = Field(default_factory=_utcnow)


class AuditEvent(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    actor_profile_id: UUID | None = None
    action: str
    resource_type: str
    resource_id: str
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_utcnow)
