"""Portable postprocess phase receipts; a started external call is never replayed."""
from __future__ import annotations

from double_miroir.domain.errors import BudgetExceededError


PHASES = ("presentation", "memory", "compaction")
TERMINALS = {"done", "skipped", "skipped_budget", "failed", "uncertain"}


def make_plan(*, presentation: bool, memory: bool, compaction: bool) -> dict:
    enabled = dict(presentation=presentation, memory=memory, compaction=compaction)
    return {"version": 1, "phases": {
        phase: {"status": "pending" if enabled[phase] else "skipped"}
        for phase in PHASES
    }}


def run_phase(plan, phase, action, persist):
    """Persist intent before dispatch and outcome afterwards.

    A crash at the started boundary is ambiguous (provider or memory effects
    may already have occurred). Resume marks it uncertain; no automatic retry.
    Other pending phases can still proceed under their live admission checks.
    """
    if plan.get("version") != 1 or phase not in PHASES:
        raise ValueError("Unsupported postprocess plan")
    row = plan["phases"][phase]
    status = row["status"]
    if status in TERMINALS:
        return status
    if status == "running":
        row.update(status="uncertain", reason="interrupted_started_phase")
        persist(phase, row)
        return row["status"]
    if status != "pending":
        raise ValueError("Invalid postprocess status")
    row["status"] = "running"
    persist(phase, row)  # if this fails, action is never dispatched
    try:
        action()
    except BudgetExceededError:
        row.update(status="skipped_budget", reason="auxiliary_budget")
    except Exception as exc:
        # Never retry this phase automatically: an external call or a write
        # could have succeeded before its failure became visible.
        row.update(status="failed", reason=type(exc).__name__)
    else:
        row["status"] = "done"
    persist(phase, row)
    return row["status"]
