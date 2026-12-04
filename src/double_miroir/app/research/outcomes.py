"""Outcome taxonomy for search.cited / research.deep (mandat §5).

Distinct terminal flavours — never collapse budget stop into « done »,
or empty retrieval into a silent success.
"""

from __future__ import annotations

from enum import StrEnum

from double_miroir.domain.entities import StopReason


class ResearchOutcome(StrEnum):
    """Product-facing distinction for research / cited-search terminals."""

    AUCUNE_SOURCE = "aucune_source"
    PARTIELLE = "partielle"
    BUDGET = "budget"
    ANNULATION = "annulation"
    TERMINE = "termine"


_BUDGET_STOPS = {
    StopReason.MAX_COST,
    StopReason.MAX_QUERIES,
    StopReason.MAX_STEPS,
    StopReason.NO_PROGRESS,
}


def classify_research_outcome(
    stop_reason: StopReason | str | None,
    *,
    source_count: int = 0,
    engine_down: bool = False,
) -> ResearchOutcome:
    """Map stop reason + retrieval cardinality to the §5 distinction."""
    if engine_down and source_count <= 0:
        return ResearchOutcome.AUCUNE_SOURCE

    reason = stop_reason
    if isinstance(reason, str):
        try:
            reason = StopReason(reason)
        except ValueError:
            reason = None

    if reason is StopReason.CANCELLED:
        return ResearchOutcome.ANNULATION

    if reason in _BUDGET_STOPS:
        return ResearchOutcome.BUDGET

    if source_count <= 0:
        return ResearchOutcome.AUCUNE_SOURCE

    if reason in {StopReason.COVERAGE_MET, StopReason.COMPLETE, None}:
        return ResearchOutcome.TERMINE

    # Any other stop with some sources is an honest partial.
    return ResearchOutcome.PARTIELLE


def classify_cited_search_outcome(
    *,
    hit_count: int,
    engine_down: bool = False,
) -> ResearchOutcome:
    """Cited search has no budget loop — only empty vs done (or engine down)."""
    if engine_down and hit_count <= 0:
        return ResearchOutcome.AUCUNE_SOURCE
    if hit_count <= 0:
        return ResearchOutcome.AUCUNE_SOURCE
    return ResearchOutcome.TERMINE
