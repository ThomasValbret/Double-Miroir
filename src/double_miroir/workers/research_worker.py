"""Research worker — thin wrapper around DeepResearchService + durable store."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from double_miroir.app.research.deep_search import DeepResearchResult, DeepResearchService
from double_miroir.domain.entities import ResearchBudget
from double_miroir.workers.base import DurableWorkerStore


class ResearchWorker:
    """Long-running deep research with checkpoint resume."""

    def __init__(
        self,
        service: DeepResearchService | None = None,
        *,
        workers: DurableWorkerStore | None = None,
    ) -> None:
        self.service = service or DeepResearchService(workers=workers)
        self.workers = self.service.workers

    def start(
        self,
        question: str,
        *,
        run_id: UUID | None = None,
        profile_id: UUID | None = None,
        project_id: UUID | None = None,
        budget: ResearchBudget | None = None,
        families: list[str] | None = None,
    ) -> DeepResearchResult:
        return self.service.run(
            question,
            run_id=run_id,
            profile_id=profile_id,
            project_id=project_id,
            budget=budget,
            families=families,
        )

    def resume(self, job_id: UUID, *, question: str | None = None) -> DeepResearchResult:
        job = self.workers.get(job_id)
        q = question or job.goal
        return self.service.run(
            q,
            run_id=job.run_id,
            profile_id=job.profile_id,
            project_id=job.project_id,
            job_id=job_id,
        )

    def status(self, job_id: UUID) -> dict[str, Any]:
        return self.service.status(job_id)
