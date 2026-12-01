"""Multimodal worker — durable jobs around image/audio/voice stub ops."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from double_miroir.app.multimodal.service import MultimodalService
from double_miroir.domain.entities import WorkerKind, WorkerStatus
from double_miroir.workers.base import DurableWorkerStore


class MultimodalWorker:
    def __init__(
        self,
        multimodal: MultimodalService | None = None,
        *,
        workers: DurableWorkerStore | None = None,
    ) -> None:
        self.multimodal = multimodal or MultimodalService()
        self.workers = workers or DurableWorkerStore()

    def run_image_generate(
        self,
        prompt: str,
        *,
        actor: UUID,
        project_id: UUID | None = None,
        run_id: UUID | None = None,
    ) -> dict[str, Any]:
        job = self.workers.create(
            kind=WorkerKind.MULTIMODAL,
            goal=f"image.generate: {prompt[:80]}",
            run_id=run_id,
            profile_id=actor,
            project_id=project_id,
            working_memory={"op": "image.generate", "prompt": prompt},
        )
        self.workers.resume(job.id)
        self.workers.checkpoint(
            job.id,
            working_memory={"op": "image.generate", "prompt": prompt, "phase": "authorized"},
            status=WorkerStatus.CHECKPOINTED,
        )
        out = self.multimodal.generate_image(
            prompt, actor=actor, project_id=project_id, run_id=run_id
        )
        completed = self.workers.complete(job.id, result=out)
        return {**out, "job_id": str(completed.id), "checkpoints": completed.checkpoint_seq}

    def run_transcribe(
        self,
        audio_ref: str,
        *,
        actor: UUID,
        run_id: UUID | None = None,
    ) -> dict[str, Any]:
        job = self.workers.create(
            kind=WorkerKind.MULTIMODAL,
            goal=f"audio.transcribe: {audio_ref}",
            run_id=run_id,
            profile_id=actor,
            working_memory={"op": "audio.transcribe", "audio_ref": audio_ref},
        )
        self.workers.resume(job.id)
        self.workers.checkpoint(
            job.id,
            working_memory={"op": "audio.transcribe", "audio_ref": audio_ref},
        )
        out = self.multimodal.transcribe(audio_ref=audio_ref, actor=actor)
        completed = self.workers.complete(job.id, result=out)
        return {**out, "job_id": str(completed.id), "checkpoints": completed.checkpoint_seq}
