"""Run orchestrator — sole component allowed to advance the ReAct machine."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from double_miroir.app.run.checkpoint import Checkpoint, apply_checkpoint, checkpoint_from_run
from double_miroir.app.run.journal import EventJournal
from double_miroir.app.telemetry.costs import CostTracker
from double_miroir.domain.entities import Budget, Run
from double_miroir.domain.errors import BudgetExceededError, DomainError
from double_miroir.domain.states import RunState, Transition, transition


class RunOrchestrator:
    """Advance runs with persisted transitions, budgets, cancel, and resume."""

    def __init__(
        self,
        journal: EventJournal | None = None,
        cost_tracker: CostTracker | None = None,
        chat_store: Any | None = None,
    ) -> None:
        self.journal = journal or EventJournal()
        self.costs = cost_tracker or CostTracker()
        self.chat_store = chat_store
        self._runs: dict[UUID, Run] = {}
        self._checkpoints: dict[str, Checkpoint] = {}
        self._working: dict[UUID, dict[str, Any]] = {}

    def create_run(
        self,
        *,
        conversation_id: UUID,
        profile_id: UUID,
        goal: str,
        project_id: UUID | None = None,
        budget: Budget | None = None,
    ) -> Run:
        run = Run(
            conversation_id=conversation_id,
            profile_id=profile_id,
            project_id=project_id,
            goal=goal,
            budget=budget or Budget(),
            state=RunState.INTAKE,
        )
        run.budget.started_at = datetime.now(timezone.utc)
        self._runs[run.id] = run
        self._working[run.id] = {}
        self._persist_run(run)
        self.journal.append(
            run.id,
            "run.created",
            state=run.state,
            payload={"goal": goal},
        )
        cp = self._save_checkpoint(run)
        run = run.model_copy(update={"checkpoint_id": cp.id})
        self._runs[run.id] = run
        self._persist_run(run)
        return run

    def get(self, run_id: UUID) -> Run:
        if run_id in self._runs:
            return self._runs[run_id]
        if self.chat_store is not None:
            run = self.chat_store.get_run(run_id)
            if run is not None:
                self._runs[run.id] = run
                self._working.setdefault(run.id, {})
                return run
        raise DomainError(f"Unknown run {run_id}")

    def update_run(self, run: Run) -> Run:
        """Replace stored run metadata (provider lock, message links, etc.)."""
        if run.id not in self._runs and self.chat_store is None:
            raise DomainError(f"Unknown run {run.id}")
        run = run.model_copy(update={"updated_at": datetime.now(timezone.utc)})
        self._runs[run.id] = run
        self._persist_run(run)
        return run

    def request_cancel(self, run_id: UUID) -> Run:
        run = self.get(run_id)
        run = run.model_copy(
            update={"cancel_requested": True, "updated_at": datetime.now(timezone.utc)}
        )
        self._runs[run_id] = run
        self._persist_run(run)
        self.journal.append(run_id, "run.cancel_requested", state=run.state)
        return run

    def advance(self, run_id: UUID, to_state: RunState, *, reason: str = "") -> Transition:
        """Validate transition, enforce budget/cancel, persist checkpoint + journal."""
        run = self.get(run_id)

        if run.cancel_requested and to_state != RunState.CANCELLED:
            to_state = RunState.CANCELLED
            reason = reason or "cancel_requested"

        if run.budget.would_exceed() and to_state not in {
            RunState.BUDGET_EXCEEDED,
            RunState.CANCELLED,
            RunState.FAILED,
            RunState.COMPLETE,
        }:
            to_state = RunState.BUDGET_EXCEEDED
            reason = reason or "budget_exceeded"

        tr = transition(run.state, to_state, reason=reason)

        # Consume a step for non-escape bookkeeping states when leaving a working state.
        if to_state not in {
            RunState.CANCELLED,
            RunState.FAILED,
            RunState.BUDGET_EXCEEDED,
        }:
            budget = run.budget.model_copy(update={"steps_used": run.budget.steps_used + 1})
            if budget.steps_used > budget.max_steps:
                raise BudgetExceededError("max_steps exceeded")
        else:
            budget = run.budget

        run = run.model_copy(
            update={
                "state": to_state,
                "budget": budget,
                "updated_at": datetime.now(timezone.utc),
            }
        )
        cp = self._save_checkpoint(run)
        run = run.model_copy(update={"checkpoint_id": cp.id})
        self._runs[run_id] = run
        self._persist_run(run)

        tr = tr.model_copy(update={"checkpoint_id": cp.id})
        self.journal.append(
            run_id,
            "run.transition",
            state=to_state,
            payload={
                "from": tr.from_state.value,
                "to": tr.to_state.value,
                "reason": reason,
                "checkpoint_id": cp.id,
            },
        )
        return tr

    def record_cost(
        self,
        run_id: UUID,
        cost_usd: float,
        *,
        label: str = "model",
        provider: str | None = None,
        model: str | None = None,
        step: str | None = None,
        tokens_in: int = 0,
        tokens_out: int = 0,
    ) -> Run:
        run = self.get(run_id)
        self.costs.record(
            run_id,
            cost_usd,
            label=label,
            provider=provider or run.provider,
            model=model or run.model,
            step=step,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
        )
        new_cost = run.budget.cost_usd_used + cost_usd
        budget = run.budget.model_copy(update={"cost_usd_used": new_cost})
        if new_cost > budget.max_cost_usd:
            run = run.model_copy(update={"budget": budget})
            self._runs[run_id] = run
            self.advance(run_id, RunState.BUDGET_EXCEEDED, reason="cost_budget_exceeded")
            return self.get(run_id)
        run = run.model_copy(
            update={"budget": budget, "updated_at": datetime.now(timezone.utc)}
        )
        self._runs[run_id] = run
        self.journal.append(
            run_id,
            "run.cost",
            state=run.state,
            payload={
                "cost_usd": cost_usd,
                "label": label,
                "total": new_cost,
                "provider": provider or run.provider,
                "step": step,
            },
        )
        return run

    def resume(self, run_id: UUID, checkpoint_id: str | None = None) -> Run:
        """Resume from last (or named) checkpoint."""
        run = self.get(run_id)
        cp_id = checkpoint_id or run.checkpoint_id
        if not cp_id or cp_id not in self._checkpoints:
            raise DomainError(f"No checkpoint available for run {run_id}")
        cp = self._checkpoints[cp_id]
        run = apply_checkpoint(run, cp)
        self._runs[run_id] = run
        self.journal.append(
            run_id,
            "run.resumed",
            state=run.state,
            payload={"checkpoint_id": cp.id},
        )
        return run

    def working_memory(self, run_id: UUID) -> dict[str, Any]:
        self.get(run_id)
        return self._working.setdefault(run_id, {})

    def save_checkpoint(
        self,
        run_id: UUID,
        *,
        working_memory: dict[str, Any] | None = None,
    ) -> Checkpoint:
        """Persist a portable checkpoint (public for failover / resume)."""
        run = self.get(run_id)
        if working_memory is not None:
            self._working[run_id] = dict(working_memory)
        cp = self._save_checkpoint(run)
        run = run.model_copy(
            update={"checkpoint_id": cp.id, "updated_at": datetime.now(timezone.utc)}
        )
        self._runs[run_id] = run
        return cp

    def get_checkpoint(self, checkpoint_id: str) -> Checkpoint:
        try:
            return self._checkpoints[checkpoint_id]
        except KeyError as exc:
            raise DomainError(f"Unknown checkpoint {checkpoint_id}") from exc

    def _save_checkpoint(self, run: Run) -> Checkpoint:
        cp = checkpoint_from_run(run, working_memory=self._working.get(run.id, {}))
        # Stable id if re-saving same logical step without new uuid each time for tests:
        # keep unique ids for auditability.
        if not cp.id:
            cp = cp.model_copy(update={"id": str(uuid4())})
        self._checkpoints[cp.id] = cp
        self.journal.append(
            run.id,
            "run.checkpoint",
            state=run.state,
            payload={"checkpoint_id": cp.id},
        )
        return cp

    def _persist_run(self, run: Run) -> None:
        if self.chat_store is not None:
            self.chat_store.upsert_run(run)
