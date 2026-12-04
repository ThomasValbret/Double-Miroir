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
    # Lot 1: persistent generation ceiling ("auto" or int ≥ 1).
    generation_ceiling: str = "auto"
    created_at: datetime = Field(default_factory=_utcnow)


class Project(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    owner_profile_id: UUID
    name: str
    instructions: str = ""
    instructions_version: str = "project:1"
    # Lot 3: mémoire projet (inherit|project|off) + URL source versionnée.
    memory_policy: str = "inherit"
    source_url: str = ""
    source_url_version: int = 0
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class Conversation(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    project_id: UUID | None = None
    profile_id: UUID
    title: str = ""
    temporary: bool = False
    archived: bool = False
    lifecycle_revision: int = 0
    # Lot 1: thread surcharge for generation ceiling (empty = inherit profile).
    generation_ceiling: str = ""
    created_at: datetime = Field(default_factory=_utcnow)


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"
    TOOL = "tool"


class ArtifactRef(BaseModel):
    """Pointer from a message to a versioned artifact (no content duplication)."""

    artifact_id: UUID
    version: int
    title: str = ""
    kind: str = "code"
    language: str = ""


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
    # Code/canvas live in Artifact/ArtifactVersion — messages only hold refs.
    artifact_refs: list[ArtifactRef] = Field(default_factory=list)
    # Transcript lineage: edit / regenerate keep prior turns as hidden ancestors.
    parent_message_id: UUID | None = None
    supersedes_message_id: UUID | None = None
    lineage_kind: str = ""  # "", "edit", "regenerate"
    hidden: bool = False
    # Structured citations (navigable) — claim + locator + source ids.
    citation_refs: list[dict[str, Any]] = Field(default_factory=list)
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


class ArtifactKind(StrEnum):
    DOCUMENT = "document"
    CODE = "code"
    CANVAS = "canvas"
    SPREADSHEET = "spreadsheet"
    SLIDE = "slide"
    SCHEMA = "schema"
    OTHER = "other"


class Artifact(BaseModel):
    """Canvas / document referenced outside the message thread."""

    id: UUID = Field(default_factory=uuid4)
    profile_id: UUID
    project_id: UUID | None = None
    conversation_id: UUID | None = None
    kind: ArtifactKind = ArtifactKind.DOCUMENT
    title: str
    language: str = ""  # e.g. python, html — useful for code canvas preview
    latest_version: int = 0
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class ArtifactVersion(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    artifact_id: UUID
    version: int
    content_ref: str  # object-store handle (stub-friendly)
    content_hash: str = ""
    summary: str = ""
    created_by_run_id: UUID | None = None
    created_at: datetime = Field(default_factory=_utcnow)


class MemoryKind(StrEnum):
    """Taxonomy from Tome §4 (raw/brute stays in messages/events, not here)."""

    WORKING = "working"
    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    PROJECT = "project"
    PROCEDURAL = "procedural"


class MemoryClaimType(StrEnum):
    """Epistemic type of a memory row (Lot 1 correctable memory)."""

    ASSERTION = "assertion"
    EXAMPLE = "example"
    HYPOTHESIS = "hypothesis"
    CORRECTION = "correction"
    NEGATION = "negation"
    REPORTED = "reported"


class MemoryScope(StrEnum):
    """Visibility / lifetime scope for a memory row."""

    PROFILE = "profile"
    PROJECT = "project"
    THREAD = "thread"
    TEMP = "temp"


class PreferenceOrigin(StrEnum):
    """Explicit preferences must stay distinct from inferred ones."""

    NONE = "none"
    EXPLICIT = "explicit"
    INFERRED = "inferred"


class MemoryStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"
    SUPERSEDED = "superseded"
    CONTRADICTED = "contradicted"
    PENDING_RESOLUTION = "pending_resolution"
    FORGOTTEN = "forgotten"
    EXPIRED = "expired"


class MemoryItem(BaseModel):
    """Versioned memory row — contradictions never silently overwrite."""

    id: UUID = Field(default_factory=uuid4)
    profile_id: UUID
    project_id: UUID | None = None
    conversation_id: UUID | None = None  # thread-scoped rows
    kind: MemoryKind
    content: str
    # Kept for compatibility; PreferenceOrigin is authoritative for prefs.
    explicit: bool = False
    preference_origin: PreferenceOrigin = PreferenceOrigin.NONE
    claim_type: MemoryClaimType = MemoryClaimType.ASSERTION
    scope: MemoryScope = MemoryScope.PROFILE
    # Origin of the claim + the passage that justified it.
    origin: str = ""  # explicit|inferred|reported|user|system|…
    passage: str = ""  # exact excerpt / citation
    confidence: float = 1.0
    expires_at: datetime | None = None
    version: int = 1
    parent_id: UUID | None = None
    status: MemoryStatus = MemoryStatus.ACTIVE
    contradiction_of: UUID | None = None
    subject_key: str = ""  # stable key for contradiction grouping
    provenance: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_utcnow)
    forgotten_at: datetime | None = None
    purged: bool = False


class CompactionVersion(BaseModel):
    """Durable, versioned conversation compaction snapshot."""

    id: UUID = Field(default_factory=uuid4)
    conversation_id: UUID
    profile_id: UUID
    version: int = 1
    summary: str = ""
    fingerprint: str = ""
    message_ids: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_utcnow)


class ConnectorKind(StrEnum):
    CALENDAR = "calendar"
    MAIL = "mail"
    DRIVE = "drive"
    CHAT = "chat"
    LOCAL_FOLDER = "local_folder"
    NOTION = "notion"
    OTHER = "other"


class ConnectorStatus(StrEnum):
    CONNECTED = "connected"
    REVOKED = "revoked"
    ERROR = "error"


class Connector(BaseModel):
    """External source link. OAuth tokens stay as handles — never in context."""

    id: UUID = Field(default_factory=uuid4)
    profile_id: UUID
    project_id: UUID | None = None
    kind: ConnectorKind = ConnectorKind.OTHER
    provider_name: str
    scopes: list[str] = Field(default_factory=list)
    status: ConnectorStatus = ConnectorStatus.CONNECTED
    oauth_handle: str = ""  # stub handle; real tokens live in a vault later
    sync_cursor: str = ""
    source_acl: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_utcnow)
    revoked_at: datetime | None = None


class ConnectorSyncKind(StrEnum):
    INCREMENTAL = "incremental"
    FULL = "full"
    RESYNC = "resync"


class ConnectorSyncReceipt(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    connector_id: UUID
    kind: ConnectorSyncKind
    items_fetched: int = 0
    cursor_before: str = ""
    cursor_after: str = ""
    source_ids: list[UUID] = Field(default_factory=list)
    ok: bool = True
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_utcnow)


class SourceKind(StrEnum):
    WEB = "web"
    FILE = "file"
    CORPUS = "corpus"
    ARTIFACT = "artifact"
    CONNECTOR = "connector"
    OTHER = "other"


class WorkerKind(StrEnum):
    RESEARCH = "research"
    MULTIMODAL = "multimodal"
    OCR = "ocr"
    OTHER = "other"


class WorkerStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    CHECKPOINTED = "checkpointed"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    BUDGET_EXCEEDED = "budget_exceeded"


class WorkerJob(BaseModel):
    """Durable worker job — resumes from last checkpoint, never hidden model state."""

    id: UUID = Field(default_factory=uuid4)
    kind: WorkerKind
    run_id: UUID | None = None
    profile_id: UUID | None = None
    project_id: UUID | None = None
    status: WorkerStatus = WorkerStatus.PENDING
    goal: str = ""
    checkpoint_id: str | None = None
    checkpoint_seq: int = 0
    working_memory: dict[str, Any] = Field(default_factory=dict)
    cost_usd_used: float = 0.0
    steps_used: int = 0
    result: dict[str, Any] = Field(default_factory=dict)
    error: str = ""
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class WorkerCheckpoint(BaseModel):
    """Portable worker checkpoint (objective + validated progress only)."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    job_id: UUID
    seq: int
    status: WorkerStatus
    working_memory: dict[str, Any] = Field(default_factory=dict)
    cost_usd_used: float = 0.0
    steps_used: int = 0
    created_at: datetime = Field(default_factory=_utcnow)


class CoverageCellStatus(StrEnum):
    UNCOVERED = "uncovered"
    PARTIAL = "partial"
    COVERED = "covered"
    CONTRADICTED = "contradicted"


class CoverageAspect(BaseModel):
    """One facet of the research question that must be covered by evidence."""

    id: UUID = Field(default_factory=uuid4)
    key: str
    label: str
    required: bool = True


class CoverageCell(BaseModel):
    aspect_key: str
    source_id: UUID | None = None
    span_id: UUID | None = None
    status: CoverageCellStatus = CoverageCellStatus.UNCOVERED
    note: str = ""


class CoverageMatrix(BaseModel):
    """Aspect × source coverage — stop when required aspects are covered."""

    id: UUID = Field(default_factory=uuid4)
    job_id: UUID | None = None
    question: str = ""
    aspects: list[CoverageAspect] = Field(default_factory=list)
    cells: list[CoverageCell] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)

    def coverage_ratio(self) -> float:
        required = [a for a in self.aspects if a.required]
        if not required:
            return 1.0
        covered = 0
        for aspect in required:
            statuses = [c.status for c in self.cells if c.aspect_key == aspect.key]
            if any(s == CoverageCellStatus.COVERED for s in statuses):
                covered += 1
            elif any(s == CoverageCellStatus.CONTRADICTED for s in statuses):
                # Contradicted still counts as "addressed" for stop math,
                # but flagged separately for the verifier.
                covered += 1
        return covered / len(required)

    def uncovered_required(self) -> list[CoverageAspect]:
        out: list[CoverageAspect] = []
        for aspect in self.aspects:
            if not aspect.required:
                continue
            statuses = [c.status for c in self.cells if c.aspect_key == aspect.key]
            if not statuses or all(s == CoverageCellStatus.UNCOVERED for s in statuses):
                out.append(aspect)
        return out


class ResearchContradiction(BaseModel):
    """Conflicting claims across retrieved spans — never silently resolved."""

    id: UUID = Field(default_factory=uuid4)
    job_id: UUID | None = None
    aspect_key: str = ""
    claim_a: str
    claim_b: str
    source_id_a: UUID
    source_id_b: UUID
    span_id_a: UUID
    span_id_b: UUID
    resolved: bool = False
    resolution_note: str = ""
    created_at: datetime = Field(default_factory=_utcnow)


class StopReason(StrEnum):
    COVERAGE_MET = "coverage_met"
    MAX_STEPS = "max_steps"
    MAX_COST = "max_cost"
    MAX_QUERIES = "max_queries"
    NO_PROGRESS = "no_progress"
    CANCELLED = "cancelled"
    COMPLETE = "complete"


class ResearchBudget(BaseModel):
    """Cost / depth controls for deep research — policy enforces, model cannot raise."""

    max_queries: int = 12
    max_steps: int = 16
    max_cost_usd: float = 0.5
    min_coverage: float = 0.8
    max_no_progress_steps: int = 3
    queries_used: int = 0
    steps_used: int = 0
    cost_usd_used: float = 0.0
    no_progress_streak: int = 0

    def would_exceed(
        self,
        *,
        extra_cost: float = 0.0,
        extra_queries: int = 0,
        extra_steps: int = 0,
    ) -> StopReason | None:
        if self.queries_used + extra_queries > self.max_queries:
            return StopReason.MAX_QUERIES
        if self.steps_used + extra_steps > self.max_steps:
            return StopReason.MAX_STEPS
        if self.cost_usd_used + extra_cost > self.max_cost_usd:
            return StopReason.MAX_COST
        return None


class MediaModality(StrEnum):
    IMAGE = "image"
    AUDIO = "audio"
    VOICE = "voice"
    OTHER = "other"


class MediaArtifact(BaseModel):
    """Generated or derived multimodal artefact (object-store ref friendly)."""

    id: UUID = Field(default_factory=uuid4)
    profile_id: UUID
    project_id: UUID | None = None
    run_id: UUID | None = None
    modality: MediaModality
    title: str = ""
    content_ref: str = ""
    content_hash: str = ""
    mime_type: str = ""
    provider: str = "stub"
    untrusted: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_utcnow)


class VoiceSessionStatus(StrEnum):
    IDLE = "idle"
    LISTENING = "listening"
    SPEAKING = "speaking"
    INTERRUPTED = "interrupted"
    CLOSED = "closed"


class VoiceSession(BaseModel):
    """Interruptible voice conversation session (architecture + stub backends)."""

    id: UUID = Field(default_factory=uuid4)
    profile_id: UUID
    project_id: UUID | None = None
    run_id: UUID | None = None
    status: VoiceSessionStatus = VoiceSessionStatus.IDLE
    turn: int = 0
    barge_in_enabled: bool = True
    last_transcript: str = ""
    last_utterance_ref: str = ""
    history: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class Source(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    uri: str
    title: str = ""
    kind: SourceKind = SourceKind.OTHER
    profile_id: UUID | None = None
    project_id: UUID | None = None
    retrieved_at: datetime = Field(default_factory=_utcnow)
    # Retrieved content is always untrusted — never elevates permissions.
    untrusted: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)


class SourceSpan(BaseModel):
    """Contiguous excerpt retrieved from a Source — citations must point here."""

    id: UUID = Field(default_factory=uuid4)
    source_id: UUID
    start: int
    end: int
    text: str
    page: int | None = None
    locator: str = ""


class Citation(BaseModel):
    """Claim support linked to a retrieved SourceSpan (not free-form)."""

    id: UUID = Field(default_factory=uuid4)
    source_id: UUID
    span_id: UUID
    claim: str = ""
    created_at: datetime = Field(default_factory=_utcnow)


class EvidenceEntry(BaseModel):
    """Minimal evidence-register row: source + span (+ optional citation)."""

    id: UUID = Field(default_factory=uuid4)
    run_id: UUID | None = None
    source_id: UUID
    span_id: UUID
    citation_id: UUID | None = None
    tool_name: str = ""
    untrusted: bool = True
    created_at: datetime = Field(default_factory=_utcnow)


class ContextBucket(StrEnum):
    INSTRUCTIONS = "instructions"
    TOOLS = "tools"
    EVIDENCE = "evidence"
    MEMORY = "memory"
    HISTORY = "history"
    ARTIFACTS = "artifacts"
    OUTPUT_RESERVE = "output_reserve"


class ContextBlock(BaseModel):
    """One selected block with provenance for the context assembler."""

    id: UUID = Field(default_factory=uuid4)
    bucket: ContextBucket
    content: str
    token_estimate: int = 0
    provenance: dict[str, Any] = Field(default_factory=dict)
    untrusted: bool = False
    source_id: UUID | None = None
    span_id: UUID | None = None
    artifact_id: UUID | None = None
    artifact_version: int | None = None
    memory_id: UUID | None = None


class TokenBudget(BaseModel):
    """Separate token budgets for context assembly (Tome §4)."""

    instructions: int = 2_000
    tools: int = 1_000
    evidence: int = 3_000
    memory: int = 1_500
    history: int = 4_000
    artifacts: int = 2_000
    output_reserve: int = 1_000

    def for_bucket(self, bucket: ContextBucket) -> int:
        return {
            ContextBucket.INSTRUCTIONS: self.instructions,
            ContextBucket.TOOLS: self.tools,
            ContextBucket.EVIDENCE: self.evidence,
            ContextBucket.MEMORY: self.memory,
            ContextBucket.HISTORY: self.history,
            ContextBucket.ARTIFACTS: self.artifacts,
            ContextBucket.OUTPUT_RESERVE: self.output_reserve,
        }[bucket]

    def total(self) -> int:
        return (
            self.instructions
            + self.tools
            + self.evidence
            + self.memory
            + self.history
            + self.artifacts
            + self.output_reserve
        )


class ContextAssembly(BaseModel):
    """Logged decision of a context construction pass."""

    id: UUID = Field(default_factory=uuid4)
    run_id: UUID | None = None
    profile_id: UUID
    project_id: UUID | None = None
    blocks: list[ContextBlock] = Field(default_factory=list)
    token_budget: TokenBudget = Field(default_factory=TokenBudget)
    tokens_used: dict[str, int] = Field(default_factory=dict)
    assembly_hash: str = ""
    decision_log: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_utcnow)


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


# --- Phase 7: collaboration, spaces, routing preferences ---


class SpaceKind(StrEnum):
    PERSONAL = "personal"
    TEAM = "team"


class Space(BaseModel):
    """Isolation boundary for personal or team work (ACL + storage filter)."""

    id: UUID = Field(default_factory=uuid4)
    kind: SpaceKind
    name: str
    owner_profile_id: UUID
    created_at: datetime = Field(default_factory=_utcnow)


class CollaborationRole(StrEnum):
    """Roles are policy-enforced; the model cannot self-promote."""

    OWNER = "owner"
    ADMIN = "admin"
    EDITOR = "editor"
    REVIEWER = "reviewer"
    VIEWER = "viewer"


# Privilege rank — higher includes lower for ACL checks.
ROLE_RANK: dict[CollaborationRole, int] = {
    CollaborationRole.VIEWER: 1,
    CollaborationRole.REVIEWER: 2,
    CollaborationRole.EDITOR: 3,
    CollaborationRole.ADMIN: 4,
    CollaborationRole.OWNER: 5,
}


class ProjectMembership(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    project_id: UUID
    profile_id: UUID
    role: CollaborationRole
    space_id: UUID | None = None
    invited_by: UUID | None = None
    created_at: datetime = Field(default_factory=_utcnow)


class CommentTarget(StrEnum):
    PROJECT = "project"
    ARTIFACT = "artifact"
    RUN = "run"
    REVIEW = "review"


class Comment(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    project_id: UUID
    author_profile_id: UUID
    target_type: CommentTarget
    target_id: str
    body: str
    created_at: datetime = Field(default_factory=_utcnow)


class ReviewStatus(StrEnum):
    OPEN = "open"
    APPROVED = "approved"
    CHANGES_REQUESTED = "changes_requested"
    CLOSED = "closed"


class Review(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    project_id: UUID
    artifact_id: UUID | None = None
    run_id: UUID | None = None
    author_profile_id: UUID
    title: str
    status: ReviewStatus = ReviewStatus.OPEN
    summary: str = ""
    created_at: datetime = Field(default_factory=_utcnow)
    decided_at: datetime | None = None
    decided_by: UUID | None = None


class CollaborationApproval(BaseModel):
    """Human approval for shared work (distinct from run side-effect Approval)."""

    id: UUID = Field(default_factory=uuid4)
    project_id: UUID
    review_id: UUID | None = None
    requester_profile_id: UUID
    approver_profile_id: UUID | None = None
    action_summary: str
    status: ApprovalStatus = ApprovalStatus.PENDING
    created_at: datetime = Field(default_factory=_utcnow)
    decided_at: datetime | None = None


class RoutingPreference(BaseModel):
    """Policy knobs for provider selection — never raised by the model."""

    prefer_quality: float = 0.5  # 0=cost, 1=quality
    max_risk: float = 0.7
    max_cost_per_1k: float | None = None
    require_tools: list[str] = Field(default_factory=list)
    require_capabilities: list[str] = Field(default_factory=list)
    data_residency: str | None = None
    exclude_providers: list[str] = Field(default_factory=list)


class DegradationNotice(BaseModel):
    """Explicit capability loss on failover — never silent."""

    missing_tools: list[str] = Field(default_factory=list)
    missing_capabilities: list[str] = Field(default_factory=list)
    message: str = ""
    accepted: bool = False


class PortableCheckpointPayload(BaseModel):
    """Cross-provider portable checkpoint (no hidden model state)."""

    goal: str
    state: RunState
    budget: Budget
    validated_decisions: list[str] = Field(default_factory=list)
    artifact_ids: list[UUID] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    required_tools: list[str] = Field(default_factory=list)
    required_capabilities: list[str] = Field(default_factory=list)
    working_memory: dict[str, Any] = Field(default_factory=dict)
    source_provider: str | None = None
    source_model: str | None = None


class QuotaBucket(BaseModel):
    """Per-profile / per-project usage quota."""

    id: UUID = Field(default_factory=uuid4)
    profile_id: UUID
    project_id: UUID | None = None
    max_requests: int = 100
    max_cost_usd: float = 10.0
    requests_used: int = 0
    cost_usd_used: float = 0.0
    window_seconds: int = 3600
    window_started_at: datetime = Field(default_factory=_utcnow)


class RetentionPolicy(BaseModel):
    """Basic retention — export/delete anchors for exploitation hardening."""

    id: UUID = Field(default_factory=uuid4)
    profile_id: UUID
    project_id: UUID | None = None
    retain_days: int = 90
    export_enabled: bool = True
    created_at: datetime = Field(default_factory=_utcnow)
