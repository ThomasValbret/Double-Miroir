"""Durable ReAct state machine.

Every transition must be persistable (checkpointed) before the next step.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Mapping

from pydantic import BaseModel, Field

from double_miroir.domain.errors import InvalidTransitionError


class RunState(StrEnum):
    INTAKE = "INTAKE"
    CLARIFY = "CLARIFY"
    CONTEXTUALIZE = "CONTEXTUALIZE"
    PLAN = "PLAN"
    SELECT_TOOL = "SELECT_TOOL"
    AUTHORIZE = "AUTHORIZE"
    ACT = "ACT"
    OBSERVE = "OBSERVE"
    VERIFY = "VERIFY"
    REPAIR = "REPAIR"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    SYNTHESIZE = "SYNTHESIZE"
    FINAL_VERIFY = "FINAL_VERIFY"
    COMMIT_MEMORY = "COMMIT_MEMORY"
    COMPLETE = "COMPLETE"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    # Lot 1: distinct terminals for output limit vs provider refusal.
    OUTPUT_LIMITED = "OUTPUT_LIMITED"
    REFUSED = "REFUSED"
    WAITING_FOR_INPUT = "WAITING_FOR_INPUT"


# Terminal states cannot leave (except WAITING / APPROVAL which resume).
TERMINAL_STATES: frozenset[RunState] = frozenset(
    {
        RunState.COMPLETE,
        RunState.CANCELLED,
        RunState.FAILED,
        RunState.BUDGET_EXCEEDED,
        RunState.OUTPUT_LIMITED,
        RunState.REFUSED,
    }
)

# From VERIFY, branching outcomes.
_VERIFY_NEXT = frozenset(
    {
        RunState.REPAIR,
        RunState.PLAN,
        RunState.APPROVAL_REQUIRED,
        RunState.SYNTHESIZE,
        RunState.WAITING_FOR_INPUT,
    }
)

# Escape hatches available from almost every non-terminal state.
_ESCAPE = frozenset(
    {
        RunState.CANCELLED,
        RunState.FAILED,
        RunState.BUDGET_EXCEEDED,
        RunState.OUTPUT_LIMITED,
        RunState.REFUSED,
        RunState.WAITING_FOR_INPUT,
    }
)

_HAPPY_PATH: Mapping[RunState, frozenset[RunState]] = {
    RunState.INTAKE: frozenset({RunState.CLARIFY, RunState.CONTEXTUALIZE}),
    RunState.CLARIFY: frozenset({RunState.CONTEXTUALIZE, RunState.WAITING_FOR_INPUT}),
    RunState.CONTEXTUALIZE: frozenset({RunState.PLAN}),
    RunState.PLAN: frozenset({RunState.SELECT_TOOL, RunState.SYNTHESIZE}),
    RunState.SELECT_TOOL: frozenset({RunState.AUTHORIZE, RunState.SYNTHESIZE}),
    RunState.AUTHORIZE: frozenset(
        {RunState.ACT, RunState.APPROVAL_REQUIRED, RunState.SELECT_TOOL}
    ),
    RunState.ACT: frozenset({RunState.OBSERVE}),
    RunState.OBSERVE: frozenset({RunState.VERIFY}),
    RunState.VERIFY: _VERIFY_NEXT,
    RunState.REPAIR: frozenset({RunState.PLAN, RunState.SELECT_TOOL, RunState.VERIFY}),
    RunState.APPROVAL_REQUIRED: frozenset(
        {RunState.AUTHORIZE, RunState.CANCELLED, RunState.WAITING_FOR_INPUT}
    ),
    RunState.SYNTHESIZE: frozenset(
        {
            RunState.FINAL_VERIFY,
            RunState.OUTPUT_LIMITED,
            RunState.REFUSED,
            RunState.CANCELLED,
        }
    ),
    RunState.FINAL_VERIFY: frozenset(
        {
            RunState.COMMIT_MEMORY,
            RunState.REPAIR,
            RunState.SYNTHESIZE,
            RunState.OUTPUT_LIMITED,
            RunState.REFUSED,
        }
    ),
    RunState.COMMIT_MEMORY: frozenset(
        {RunState.COMPLETE, RunState.OUTPUT_LIMITED, RunState.REFUSED}
    ),
    RunState.WAITING_FOR_INPUT: frozenset(
        {
            RunState.CLARIFY,
            RunState.CONTEXTUALIZE,
            RunState.PLAN,
            RunState.AUTHORIZE,
            RunState.CANCELLED,
        }
    ),
}


def allowed_transitions(state: RunState) -> frozenset[RunState]:
    """Return legal next states from `state`."""
    if state in TERMINAL_STATES:
        return frozenset()
    base = set(_HAPPY_PATH.get(state, frozenset()))
    if state not in {
        RunState.APPROVAL_REQUIRED,
        RunState.WAITING_FOR_INPUT,
    }:
        base |= _ESCAPE
    elif state == RunState.WAITING_FOR_INPUT:
        base |= {RunState.CANCELLED, RunState.FAILED, RunState.BUDGET_EXCEEDED}
    return frozenset(base)


class Transition(BaseModel):
    """A persistable state change."""

    from_state: RunState
    to_state: RunState
    reason: str = ""
    checkpoint_id: str | None = None
    metadata: dict[str, object] = Field(default_factory=dict)


def transition(from_state: RunState, to_state: RunState, *, reason: str = "") -> Transition:
    """Validate and build a transition. Raises InvalidTransitionError if illegal."""
    allowed = allowed_transitions(from_state)
    if to_state not in allowed:
        raise InvalidTransitionError(
            f"Cannot transition from {from_state} to {to_state}; "
            f"allowed: {sorted(s.value for s in allowed)}"
        )
    return Transition(from_state=from_state, to_state=to_state, reason=reason)
