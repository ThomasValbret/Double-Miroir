"""Durable DAG orchestration over the existing mission/run contracts.

The root snapshot is the sole budget/acceptance ledger. A branch is a scoped
projection, not another mission or a second inference engine. The scheduler
serializes transitions, never provider streams; each stream owns its run lease.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from double_miroir.domain.errors import DomainError, VersionConflictError
from double_miroir.domain.states import RunState, TERMINAL_STATES


class TransportSwitch(BaseModel):
    previous: int
    selected: int
    reason: str


class DagSlot(BaseModel):
    index: int
    status: Literal["ready", "dispatching", "running", "review", "blocked",
                    "cancelling", "cancelled", "accepted"] = "ready"
    active_run_id: UUID | None = None
    dispatch_key: str | None = None
    detail: str = ""
    transport_index: int = 0
    transport_switches: list[TransportSwitch] = Field(default_factory=list)


ACTIVE = {"dispatching", "running", "cancelling"}


def runnable_indices(objectives, slots):
    """Only accepted predecessors satisfy an edge, not completed transports."""
    accepted = {s.index for s in slots if s.status == "accepted"}
    return [s.index for s in slots if s.status == "ready"
            and set(objectives[s.index].depends_on) <= accepted]


def dag_status(mission, slots, *, cancelling=None):
    if all(s.status == "accepted" for s in slots):
        return "complete"
    cancel = mission.dag_cancel_requested if cancelling is None else cancelling
    if cancel:
        return "cancelling" if any(s.status not in {"accepted", "blocked", "cancelled"} for s in slots) else "cancelled"
    if any(s.status in ACTIVE for s in slots):
        return "running"
    if runnable_indices(mission.spec.objectives, slots):
        return "ready"
    if any(s.status == "review" for s in slots):
        return "review"
    return "blocked"


class MissionDagMixin:
    def _is_dag_root(self, mission):
        return bool(mission.spec.dag_parallelism) and not getattr(self, "_dag_branch", False)

    def _dag_lock(self, mid):
        # Session-owned advisory lock; a process death releases it. Never hold
        # this across an execution stream. The ordinary per-run lease remains
        # the only authority to execute a linked run.
        return self.store.command_lock(f"mission-dag:{mid}")

    def _branch(self, index):
        from double_miroir.app.run.dag_branch import DagBranchService
        return DagBranchService(self, index)

    def _dag_check_slots(self, mission):
        if [s.index for s in mission.dag_slots] != list(range(len(mission.spec.objectives))):
            raise DomainError("Invalid persisted DAG slot layout")
        if (len(mission.dag_fallback_bindings) != len(mission.spec.dag_fallback_transports)
                or any(not 0 <= s.transport_index <= len(mission.dag_fallback_bindings) for s in mission.dag_slots)):
            raise DomainError("Invalid persisted DAG transport bindings")
        accepted = {s.index for s in mission.dag_slots if s.status == "accepted"}
        witnesses = [a.objective_index for a in mission.acquired]
        if len(witnesses) != len(set(witnesses)) or set(witnesses) != accepted:
            raise DomainError("DAG accepted slots and witnesses disagree")

    def _dag_pump_locked(self, actor, mid, *, launch, new_limit=None, scheduled=False):
        mission = self.get(actor, mid)
        self._dag_check_slots(mission)
        if mission.status in {"complete", "cancelled"}:
            return mission
        if scheduled and not mission.schedule_enabled and not mission.dag_cancel_requested:
            return mission
        if not mission.dag_cancel_requested:
            self._check_acquired(mission)
        # Reconcile durable commands and terminal runs before allocating slots.
        # A missing command retains its reservation and capacity. It is not a
        # failed task eligible for retry.
        for index in range(len(mission.dag_slots)):
            mission = self.get(actor, mid)
            slot = mission.dag_slots[index]
            branch = self._branch(index)
            if mission.dag_cancel_requested:
                if slot.status == "dispatching":
                    branch.tick(actor, mid, launch=False)
                    mission = self.get(actor, mid)
                    slot = mission.dag_slots[index]
                if slot.status == "running":
                    branch._save(branch.get(actor, mid), status="cancelling", detail="cancel_requested")
                    branch.tick(actor, mid, launch=False)
                elif slot.status == "cancelling":
                    branch.tick(actor, mid, launch=False)
                elif slot.status in {"ready", "review"}:
                    branch._save(branch.get(actor, mid), status="cancelled", detail="cancelled_by_operator")
                continue
            if slot.status in ACTIVE or slot.status == "review":
                branch.tick(actor, mid, launch=False)
        mission = self.get(actor, mid)
        if not mission.dag_cancel_requested and not self._aux_blocked(mission):
            active = sum(s.status in ACTIVE for s in mission.dag_slots)
            capacity = max(0, mission.spec.dag_parallelism - active)
            if new_limit is not None:
                # The synchronous driver's budget includes already linked runs.
                capacity = min(capacity, max(0, new_limit - active))
            for index in runnable_indices(mission.spec.objectives, mission.dag_slots)[:capacity]:
                branch = self._branch(index)
                if branch.select_transport(actor, mid):
                    branch.tick(actor, mid, launch=False)
                mission = self.get(actor, mid)
                if self._aux_blocked(mission):
                    break
        mission = self.get(actor, mid)
        if launch:
            for slot in mission.dag_slots:
                if slot.status not in {"running", "cancelling"}:
                    continue
                run = self._run(mission, slot.active_run_id)
                if slot.status == "cancelling" or run.state not in {RunState.WAITING_FOR_INPUT, RunState.APPROVAL_REQUIRED}:
                    self.service.ensure_executor(run.id)
        return mission

    def dag_tick(self, actor, mid, *, launch=True, new_limit=None, scheduled=False):
        with self._dag_lock(mid):
            return self._dag_pump_locked(actor, mid, launch=launch, new_limit=new_limit, scheduled=scheduled)

    def dag_drive(self, actor, mid, *, max_runs, scheduled=False):
        """Bounded waves; streams overlap, all admission/acceptance is serialized."""
        remaining = max_runs
        attempted = set()
        while remaining:
            mission = self.dag_tick(actor, mid, launch=False, new_limit=remaining, scheduled=scheduled)
            if scheduled and not mission.schedule_enabled and not mission.dag_cancel_requested:
                return mission
            run_ids = []
            for slot in mission.dag_slots:
                if slot.status not in {"running", "cancelling"} or slot.active_run_id in attempted:
                    continue
                run = self._run(mission, slot.active_run_id)
                if slot.status != "cancelling" and run.state in {RunState.WAITING_FOR_INPUT, RunState.APPROVAL_REQUIRED}:
                    continue
                run_ids.append(run.id)
            run_ids = run_ids[:remaining]
            if not run_ids:
                return mission

            def execute(rid):
                # If another process already owns the run, stream_run returns
                # without performing effects. Do not retry it in this drive.
                for _ in self.service.stream_run(rid):
                    pass

            with ThreadPoolExecutor(max_workers=min(len(run_ids), mission.spec.dag_parallelism)) as pool:
                list(pool.map(execute, run_ids))
            attempted.update(run_ids)
            remaining -= len(run_ids)
            mission = self.dag_tick(actor, mid, launch=False, new_limit=0, scheduled=scheduled)
            if mission.status in {"complete", "cancelled", "blocked"}:
                return mission
        return mission

    def _dag_operator(self, actor, mid, revision, index, action, note=None):
        with self._dag_lock(mid):
            mission = self.get(actor, mid)
            self._dag_check_slots(mission)
            if mission.revision != revision or mission.dag_cancel_requested:
                raise VersionConflictError("DAG changed or is cancelling; reload")
            if index is None or not 0 <= index < len(mission.dag_slots):
                raise DomainError("DAG action requires objective_index")
            branch = self._branch(index)
            if action == "accept":
                branch.accept(actor, mid, revision, note)
            elif action == "reject":
                branch.reject(actor, mid, revision, note)
            else:
                branch.review(actor, mid, revision)
            return self.get(actor, mid)

    def dag_cancel(self, actor, mid):
        with self._dag_lock(mid):
            mission = self.get(actor, mid)
            if mission.status in {"complete", "cancelled"}:
                return mission
            if not mission.dag_cancel_requested:
                mission = self._save(mission, dag_cancel_requested=True,
                    schedule_enabled=False, status="cancelling", detail="cancel_requested")
            return self._dag_pump_locked(actor, mid, launch=True, new_limit=0)

    def set_schedule(self, actor, mid, revision, enabled):
        """Explicit opt-in; toggling off does not cancel already admitted runs."""
        if not isinstance(enabled, bool):
            raise DomainError("enabled must be a boolean")
        with self._dag_lock(mid):
            mission = self.get(actor, mid)
            if not mission.spec.dag_parallelism:
                raise DomainError("Scheduling requires a DAG mission")
            if mission.revision != revision:
                raise VersionConflictError("DAG changed; reload")
            if mission.status in {"complete", "cancelled", "cancelling"}:
                raise DomainError("Terminal or cancelling mission cannot be scheduled")
            if mission.schedule_enabled == enabled:
                return mission
            return self._save(mission, schedule_enabled=enabled)

    def result_manifest(self, actor, mid):
        mission = self.get(actor, mid)
        if mission.spec.dag_parallelism:
            self._dag_check_slots(mission)
        self._check_acquired(mission)
        items = []
        for witness in sorted(mission.acquired, key=lambda a: a.objective_index):
            obj = mission.spec.objectives[witness.objective_index]
            msg = self._message(mission, self._run(mission, witness.run_id))
            items.append({**witness.model_dump(mode="json"), "task": obj.task,
                "depends_on": obj.depends_on, "criterion": obj.criterion,
                "excerpt": msg.content[:1200], "truncated": len(msg.content) > 1200,
                "citations": msg.model_dump(mode="json").get("citation_refs", [])})
        return {"mission_id": str(mid), "revision": mission.revision,
                "status": mission.status, "accepted": items,
                "missing_indices": sorted(set(range(len(mission.spec.objectives))) -
                                          {a.objective_index for a in mission.acquired})}
