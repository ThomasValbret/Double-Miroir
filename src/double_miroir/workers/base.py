"""Durable worker job store — persist before each step, resume from checkpoint."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from double_miroir.domain.entities import (
    WorkerCheckpoint,
    WorkerJob,
    WorkerKind,
    WorkerStatus,
)
from double_miroir.domain.errors import NotFoundError, PolicyDeniedError


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class DurableWorkerStore:
    """In-memory durable job + checkpoint ledger (PG schema in migration 006)."""

    def __init__(self) -> None:
        self._jobs: dict[UUID, WorkerJob] = {}
        self._checkpoints: dict[str, WorkerCheckpoint] = {}
        self._by_job: dict[UUID, list[str]] = {}

    def create(
        self,
        *,
        kind: WorkerKind,
        goal: str,
        run_id: UUID | None = None,
        profile_id: UUID | None = None,
        project_id: UUID | None = None,
        working_memory: dict[str, Any] | None = None,
    ) -> WorkerJob:
        job = WorkerJob(
            kind=kind,
            goal=goal,
            run_id=run_id,
            profile_id=profile_id,
            project_id=project_id,
            status=WorkerStatus.PENDING,
            working_memory=working_memory or {},
        )
        self._jobs[job.id] = job
        self._by_job[job.id] = []
        return job

    def get(self, job_id: UUID) -> WorkerJob:
        try:
            return self._jobs[job_id]
        except KeyError as exc:
            raise NotFoundError(f"Unknown worker job {job_id}") from exc

    def list_jobs(
        self,
        *,
        profile_id: UUID | None = None,
        kind: WorkerKind | None = None,
    ) -> list[WorkerJob]:
        rows = list(self._jobs.values())
        if profile_id is not None:
            rows = [j for j in rows if j.profile_id == profile_id]
        if kind is not None:
            rows = [j for j in rows if j.kind == kind]
        return rows

    def checkpoint(
        self,
        job_id: UUID,
        *,
        working_memory: dict[str, Any] | None = None,
        cost_usd_used: float | None = None,
        steps_used: int | None = None,
        status: WorkerStatus = WorkerStatus.CHECKPOINTED,
    ) -> WorkerCheckpoint:
        job = self.get(job_id)
        if job.status in {WorkerStatus.COMPLETED, WorkerStatus.CANCELLED}:
            raise PolicyDeniedError(f"Cannot checkpoint terminal job {job_id}")
        mem = working_memory if working_memory is not None else dict(job.working_memory)
        cost = job.cost_usd_used if cost_usd_used is None else cost_usd_used
        steps = job.steps_used if steps_used is None else steps_used
        seq = job.checkpoint_seq + 1
        cp = WorkerCheckpoint(
            job_id=job_id,
            seq=seq,
            status=status,
            working_memory=mem,
            cost_usd_used=cost,
            steps_used=steps,
        )
        self._checkpoints[cp.id] = cp
        self._by_job.setdefault(job_id, []).append(cp.id)
        self._jobs[job_id] = job.model_copy(
            update={
                "status": status,
                "checkpoint_id": cp.id,
                "checkpoint_seq": seq,
                "working_memory": mem,
                "cost_usd_used": cost,
                "steps_used": steps,
                "updated_at": _utcnow(),
            }
        )
        return cp

    def resume(self, job_id: UUID) -> WorkerJob:
        """Resume from the latest checkpoint (or leave PENDING → RUNNING)."""
        job = self.get(job_id)
        if job.status == WorkerStatus.CANCELLED:
            raise PolicyDeniedError(f"Job {job_id} was cancelled")
        if job.status == WorkerStatus.COMPLETED:
            return job
        # BUDGET_EXCEEDED jobs may resume when the caller raises the policy budget.
        if job.checkpoint_id:
            cp = self._checkpoints[job.checkpoint_id]
            job = job.model_copy(
                update={
                    "status": WorkerStatus.RUNNING,
                    "working_memory": dict(cp.working_memory),
                    "cost_usd_used": cp.cost_usd_used,
                    "steps_used": cp.steps_used,
                    "updated_at": _utcnow(),
                }
            )
        else:
            job = job.model_copy(
                update={"status": WorkerStatus.RUNNING, "updated_at": _utcnow()}
            )
        self._jobs[job_id] = job
        return job

    def complete(
        self,
        job_id: UUID,
        *,
        result: dict[str, Any] | None = None,
        working_memory: dict[str, Any] | None = None,
    ) -> WorkerJob:
        job = self.get(job_id)
        mem = working_memory if working_memory is not None else dict(job.working_memory)
        # Final checkpoint before COMPLETED.
        self.checkpoint(
            job_id,
            working_memory=mem,
            status=WorkerStatus.CHECKPOINTED,
        )
        job = self.get(job_id)
        updated = job.model_copy(
            update={
                "status": WorkerStatus.COMPLETED,
                "result": result or {},
                "working_memory": mem,
                "updated_at": _utcnow(),
            }
        )
        self._jobs[job_id] = updated
        return updated

    def fail(self, job_id: UUID, error: str) -> WorkerJob:
        job = self.get(job_id)
        updated = job.model_copy(
            update={
                "status": WorkerStatus.FAILED,
                "error": error,
                "updated_at": _utcnow(),
            }
        )
        self._jobs[job_id] = updated
        return updated

    def cancel(self, job_id: UUID) -> WorkerJob:
        job = self.get(job_id)
        updated = job.model_copy(
            update={"status": WorkerStatus.CANCELLED, "updated_at": _utcnow()}
        )
        self._jobs[job_id] = updated
        return updated

    def mark_budget_exceeded(self, job_id: UUID, *, reason: str) -> WorkerJob:
        job = self.get(job_id)
        updated = job.model_copy(
            update={
                "status": WorkerStatus.BUDGET_EXCEEDED,
                "error": reason,
                "updated_at": _utcnow(),
            }
        )
        self._jobs[job_id] = updated
        return updated

    def list_checkpoints(self, job_id: UUID) -> list[WorkerCheckpoint]:
        ids = self._by_job.get(job_id, [])
        return [self._checkpoints[i] for i in ids if i in self._checkpoints]

    def latest_checkpoint(self, job_id: UUID) -> WorkerCheckpoint | None:
        cps = self.list_checkpoints(job_id)
        return cps[-1] if cps else None
