"""Distinct completion outcomes: complete / limit / cancel / refuse."""

from __future__ import annotations

from enum import StrEnum

from double_miroir.domain.states import RunState


class CompletionOutcome(StrEnum):
    COMPLETE = "complete"
    LIMIT = "limit"
    CANCEL = "cancel"
    REFUSE = "refuse"


def outcome_from_finish(
    finish_reason: str | None,
    *,
    cancel_requested: bool = False,
) -> CompletionOutcome:
    """Map provider finish + cancel flag onto the four harness outcomes."""
    if cancel_requested:
        return CompletionOutcome.CANCEL
    reason = (finish_reason or "stop").strip().lower()
    if reason in {"length", "max_tokens"}:
        return CompletionOutcome.LIMIT
    if reason in {"refusal", "content_filter", "content_filtered", "safety"}:
        return CompletionOutcome.REFUSE
    if reason in {"interrupted", "cancelled", "canceled"}:
        return CompletionOutcome.CANCEL
    return CompletionOutcome.COMPLETE


def terminal_state_for_outcome(outcome: CompletionOutcome) -> RunState:
    """Map outcome onto a distinct terminal RunState."""
    if outcome is CompletionOutcome.CANCEL:
        return RunState.CANCELLED
    if outcome is CompletionOutcome.LIMIT:
        return RunState.OUTPUT_LIMITED
    if outcome is CompletionOutcome.REFUSE:
        return RunState.REFUSED
    return RunState.COMPLETE
