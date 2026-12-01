"""Stop criteria for deep research — policy decides when to halt."""

from __future__ import annotations

from double_miroir.domain.entities import CoverageMatrix, ResearchBudget, StopReason


def evaluate_stop(
    budget: ResearchBudget,
    matrix: CoverageMatrix,
    *,
    cancelled: bool = False,
    new_evidence_count: int = 0,
) -> StopReason | None:
    """Return a stop reason if research should halt; None means continue."""
    if cancelled:
        return StopReason.CANCELLED

    exceeded = budget.would_exceed()
    if exceeded is not None:
        return exceeded

    if matrix.coverage_ratio() >= budget.min_coverage and not matrix.uncovered_required():
        return StopReason.COVERAGE_MET

    # Soft coverage: ratio alone can stop when all required have at least a cell.
    if matrix.coverage_ratio() >= budget.min_coverage:
        return StopReason.COVERAGE_MET

    if new_evidence_count == 0 and budget.no_progress_streak >= budget.max_no_progress_steps:
        return StopReason.NO_PROGRESS

    return None
