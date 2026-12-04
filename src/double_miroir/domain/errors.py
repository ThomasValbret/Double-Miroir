"""Domain errors — no network dependencies."""


class DomainError(Exception):
    """Base class for domain failures."""


class InvalidTransitionError(DomainError):
    """Illegal ReAct state transition."""


class BudgetExceededError(DomainError):
    """Run budget (steps, cost, duration) exceeded."""


class PolicyDeniedError(DomainError):
    """Policy refused a model proposal. The model proposes; policy decides."""


class UntrustedContentError(DomainError):
    """Tool / retrieved content attempted to alter trust or permissions."""


class IdempotencyConflictError(DomainError):
    """Same idempotency key already used with a different payload."""


class IsolationError(DomainError):
    """Cross-profile or cross-project access denied by storage isolation."""


class NotFoundError(DomainError):
    """Requested entity does not exist (or is invisible under current ACL)."""


class VersionConflictError(DomainError):
    """Optimistic concurrency conflict on a versioned canvas artifact."""
