"""Checkpoint helpers for durable resume."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from double_miroir.domain.entities import Budget, Run
from double_miroir.domain.states import RunState


class Checkpoint(BaseModel):
    """Portable checkpoint — objective, validated decisions, no hidden model state."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    run_id: UUID
    state: RunState
    goal: str
    budget: Budget
    working_memory: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


def checkpoint_from_run(run: Run, *, working_memory: dict[str, Any] | None = None) -> Checkpoint:
    return Checkpoint(
        run_id=run.id,
        state=run.state,
        goal=run.goal,
        budget=run.budget.model_copy(deep=True),
        working_memory=deepcopy(working_memory or {}),
    )


def apply_checkpoint(run: Run, checkpoint: Checkpoint) -> Run:
    if checkpoint.run_id != run.id:
        raise ValueError("Checkpoint run_id does not match run")
    return run.model_copy(
        update={
            "state": checkpoint.state,
            "goal": checkpoint.goal,
            "budget": checkpoint.budget.model_copy(deep=True),
            "checkpoint_id": checkpoint.id,
            "updated_at": datetime.now(timezone.utc),
        }
    )
