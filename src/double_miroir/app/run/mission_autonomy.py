"""Autonomous but bounded mission execution and repair receipts."""
from __future__ import annotations

from hashlib import sha256
from uuid import UUID
from double_miroir.app.run.production import PRODUCTION_MODES

from pydantic import BaseModel, ConfigDict, Field


class WorkerTransport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str = Field(min_length=1, max_length=200)
    model: str = Field(default="", max_length=200)
    connection_id: UUID | None = None


class BoundWorker(BaseModel):
    provider: str
    model: str
    connection_id: UUID | None = None
    connection_revision: int | None = None

    @classmethod
    def from_admission(cls, admitted):
        pack, conn = admitted["pack"], admitted["conn"]
        return cls(provider=pack.provider, model=pack.model,
                   connection_id=conn.id if conn is not None else None,
                   connection_revision=int(conn.revision) if conn is not None else None)


class RepairReceipt(BaseModel):
    objective_index: int
    run_id: UUID
    message_id: UUID
    content_hash: str
    reason: str = Field(max_length=1000)
    plan_revision: int


class MissionAutonomyMixin:
    def _objective_attempt(self, mission):
        return sum(a.objective_index == mission.cursor for a in mission.repairs)

    def _worker_mode(self, mission):
        return mission.spec.objectives[mission.cursor].worker_mode

    def _binding(self, mission):
        if self._worker_mode(mission) and mission.worker_binding is not None:
            return mission.worker_binding
        return BoundWorker(provider=mission.bound_provider, model=mission.bound_model,
                           connection_id=mission.bound_connection_id,
                           connection_revision=mission.connection_revision)

    def _worker_transport(self, mission):
        return mission.spec.worker_transport if self._worker_mode(mission) else None

    def _execution_transport(self, mission):
        worker = self._worker_transport(mission)
        if worker is not None:
            return self.service._admit_transport(actor=mission.profile_id, provider=worker.provider,
                model=worker.model, connection_id=worker.connection_id, effort=mission.spec.effort)
        return self._transport(mission.spec, mission.profile_id)

    def _route(self, mission):
        mode = self._worker_mode(mission)
        if mode:
            return f"mission-worker:{mode}:{mission.id}:{mission.cursor}:{mission.plan_revision}:{self._objective_attempt(mission)}"
        return f"mission:{mission.id}:{mission.cursor}:{mission.plan_revision}"

    def _dispatch_key(self, mission):
        attempt = self._objective_attempt(mission)
        prefix = f"mission:{mission.id}:{mission.cursor}"
        return f"{prefix}:repair:{attempt}" if attempt else prefix

    def _allocation(self, mission):
        spec = mission.spec
        if self._objective_attempt(mission):
            return spec.repair_budget_usd / spec.max_repairs
        execution = spec.max_cost_usd - spec.cognition_budget_usd - spec.repair_budget_usd
        if spec.dag_cost_weights:
            return execution * spec.dag_cost_weights[mission.cursor] / sum(spec.dag_cost_weights)
        return execution / len(spec.objectives)

    def _execution_advice(self, mission):
        advice = self._specialist_advice(mission)
        if not self._worker_mode(mission):
            return advice
        # No entire history, profile memory, or project corpus crosses the
        # worker boundary. Dependency excerpts are independently rechecked.
        data = {"role": "restricted_worker_context",
                "dependencies": self._dependencies(mission), "specialist": advice}
        if self._worker_mode(mission) in PRODUCTION_MODES:
            data["production_inputs"] = self._production_inputs(mission)
        previous = next((p for p in reversed(mission.repairs)
                         if p.objective_index == mission.cursor), None)
        if previous is not None:
            run = self._run(mission, previous.run_id)
            message = self._message(mission, run)
            if (message is None or message.id != previous.message_id
                    or sha256(message.content.encode()).hexdigest() != previous.content_hash):
                from double_miroir.domain.errors import DomainError
                raise DomainError("Rejected candidate changed before repair")
            data["repair"] = {"attempt": self._objective_attempt(mission),
                "previous_excerpt": message.content[:1600],
                "truncated": len(message.content) > 1600,
                "reason": previous.reason, "previous_sha256": previous.content_hash}
        return data

    def _repair_stop(self, mission, reason):
        if mission.detail == reason:
            return mission
        return self._save(mission, detail=reason)

    def _consider_repair(self, mission):
        """Only repair a known complete, strictly text-only candidate.

        Never replay a failed/uncertain run, effect or tool call. A new run
        receives a fresh identity and consumes a distinct budget allocation.
        """
        if mission.status != "review" or self._aux_blocked(mission):
            return mission
        spec = mission.spec
        obj = spec.objectives[mission.cursor]
        if not spec.max_repairs or obj.worker_mode != "text" or not obj.text_only:
            return mission
        run = self._run(mission, mission.active_run_id)
        message = self._message(mission, run)
        if message is None or not self._pure_text_witness(run, message):
            return mission
        digest = sha256(message.content.encode()).hexdigest()
        if obj.exact_output is not None:
            if message.content == obj.exact_output:
                return mission
            reason = "The exact output criterion was not met. Change the candidate, not the criterion."
        else:
            review = self._attempt(mission, "review")
            if (not review or review.status != "complete"
                    or review.input_hash != digest or review.result.get("verdict") != "fail"):
                return mission
            reason = str(review.result.get("reason") or "")[:800]
        self._check_acquired(mission)
        if any(p.objective_index == mission.cursor and p.content_hash == digest for p in mission.repairs):
            return self._repair_stop(mission, "repair_stagnation_identical_candidate")
        if obj.exact_output is None and review.result.get("same_failure"):
            return self._repair_stop(mission, "repair_stagnation_same_failure")
        if len(mission.repairs) >= spec.max_repairs:
            return self._repair_stop(mission, "repair_budget_exhausted")
        repair = RepairReceipt(objective_index=mission.cursor, run_id=run.id,
            message_id=message.id, content_hash=digest, reason=reason,
            plan_revision=mission.plan_revision)
        return self._save(mission, status="ready", active_run_id=None,
                          dispatch_key=None, repairs=[*mission.repairs, repair],
                          detail="repair_queued")
