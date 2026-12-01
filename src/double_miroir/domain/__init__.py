"""Domain types, ReAct state machine, invariants.

No network provider imports allowed in this package.
"""

from double_miroir.domain.entities import (
    Account,
    Approval,
    Artifact,
    ArtifactVersion,
    AuditEvent,
    Budget,
    Conversation,
    Environment,
    MemoryItem,
    Message,
    Profile,
    Project,
    ProviderReceipt,
    Run,
    RunEvent,
    Source,
    SourceSpan,
    ToolGrant,
    ToolInvocation,
)
from double_miroir.domain.errors import (
    BudgetExceededError,
    DomainError,
    IdempotencyConflictError,
    InvalidTransitionError,
    PolicyDeniedError,
    UntrustedContentError,
)
from double_miroir.domain.receipts import EffectClass, SideEffectReceipt
from double_miroir.domain.states import RunState, Transition, allowed_transitions, transition

__all__ = [
    "Account",
    "Approval",
    "Artifact",
    "ArtifactVersion",
    "AuditEvent",
    "Budget",
    "BudgetExceededError",
    "Conversation",
    "DomainError",
    "EffectClass",
    "Environment",
    "IdempotencyConflictError",
    "InvalidTransitionError",
    "MemoryItem",
    "Message",
    "PolicyDeniedError",
    "Profile",
    "Project",
    "ProviderReceipt",
    "Run",
    "RunEvent",
    "RunState",
    "SideEffectReceipt",
    "Source",
    "SourceSpan",
    "ToolGrant",
    "ToolInvocation",
    "Transition",
    "UntrustedContentError",
    "allowed_transitions",
    "transition",
]
