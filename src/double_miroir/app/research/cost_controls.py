"""Research cost controls — model proposes queries; policy enforces budgets."""

from __future__ import annotations

from uuid import UUID

from double_miroir.app.telemetry.costs import CostTracker
from double_miroir.domain.entities import ResearchBudget, StopReason
from double_miroir.domain.errors import BudgetExceededError


# Stub unit costs (no live providers).
QUERY_COST_USD = 0.01
SYNTHESIS_COST_USD = 0.02


class ResearchCostController:
    """Tracks query/step/cost usage against a ResearchBudget."""

    def __init__(
        self,
        budget: ResearchBudget | None = None,
        *,
        cost_tracker: CostTracker | None = None,
        run_id: UUID | None = None,
    ) -> None:
        self.budget = budget or ResearchBudget()
        self.costs = cost_tracker or CostTracker()
        self.run_id = run_id

    def authorize_query(self, *, estimated_cost: float = QUERY_COST_USD) -> None:
        reason = self.budget.would_exceed(extra_cost=estimated_cost, extra_queries=1, extra_steps=1)
        if reason is not None:
            raise BudgetExceededError(f"Research budget stop: {reason.value}")

    def record_query(self, *, cost_usd: float = QUERY_COST_USD, label: str = "research.query") -> None:
        self.budget.queries_used += 1
        self.budget.steps_used += 1
        self.budget.cost_usd_used += cost_usd
        if self.run_id is not None:
            self.costs.record(self.run_id, cost_usd, label=label)

    def record_progress(self, *, new_evidence: int) -> None:
        if new_evidence <= 0:
            self.budget.no_progress_streak += 1
        else:
            self.budget.no_progress_streak = 0

    def snapshot(self) -> dict[str, float | int | str]:
        return {
            "queries_used": self.budget.queries_used,
            "steps_used": self.budget.steps_used,
            "cost_usd_used": round(self.budget.cost_usd_used, 6),
            "max_queries": self.budget.max_queries,
            "max_steps": self.budget.max_steps,
            "max_cost_usd": self.budget.max_cost_usd,
            "min_coverage": self.budget.min_coverage,
            "no_progress_streak": self.budget.no_progress_streak,
        }

    @staticmethod
    def stop_from_error(exc: BudgetExceededError) -> StopReason:
        msg = str(exc)
        for reason in StopReason:
            if reason.value in msg:
                return reason
        return StopReason.MAX_COST
