"""Distinct completion outcomes: complete / limit / cancel / refuse / error."""

from __future__ import annotations

from enum import StrEnum

from double_miroir.domain.states import RunState


class CompletionOutcome(StrEnum):
    COMPLETE = "complete"
    LIMIT = "limit"
    CANCEL = "cancel"
    REFUSE = "refuse"
    ERROR = "error"
    BUDGET = "budget"


def outcome_from_finish(
    finish_reason: str | None,
    *,
    cancel_requested: bool = False,
) -> CompletionOutcome:
    """Map provider finish + cancel flag onto distinct harness outcomes.

    Empty / unknown without an explicit successful stop is not COMPLETE:
    premature EOF and provider faults must not look like a clean finish.
    """
    if cancel_requested:
        return CompletionOutcome.CANCEL
    reason = (finish_reason or "").strip().lower()
    if not reason:
        # No terminal marker from the provider → coupure, not success.
        return CompletionOutcome.CANCEL
    if reason in {"length", "max_tokens", "tool_limit", "tool_calls"}:
        return CompletionOutcome.LIMIT
    if reason in {
        "refusal",
        "content_filter",
        "content_filtered",
        "safety",
        "context_overflow",
        "input_exceeds_window",
    }:
        return CompletionOutcome.REFUSE
    if reason in {"interrupted", "cancelled", "canceled"}:
        return CompletionOutcome.CANCEL
    if reason == "budget_exceeded":
        return CompletionOutcome.BUDGET
    if reason in {"error", "failed", "failure"}:
        return CompletionOutcome.ERROR
    if reason == "stop":
        return CompletionOutcome.COMPLETE
    # Unknown vendor token: treat as error rather than silent success.
    return CompletionOutcome.ERROR


def terminal_state_for_outcome(outcome: CompletionOutcome) -> RunState:
    """Map outcome onto a distinct terminal RunState."""
    if outcome is CompletionOutcome.CANCEL:
        return RunState.CANCELLED
    if outcome is CompletionOutcome.LIMIT:
        return RunState.OUTPUT_LIMITED
    if outcome is CompletionOutcome.REFUSE:
        return RunState.REFUSED
    if outcome is CompletionOutcome.BUDGET:
        return RunState.BUDGET_EXCEEDED
    if outcome is CompletionOutcome.ERROR:
        return RunState.FAILED
    return RunState.COMPLETE
