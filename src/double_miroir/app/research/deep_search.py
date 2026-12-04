"""Deep durable research service — coverage, evidence, contradictions, stop/cost."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from double_miroir.app.research.contradictions import find_contradictions
from double_miroir.app.research.cost_controls import QUERY_COST_USD, ResearchCostController
from double_miroir.app.research.coverage import empty_matrix, mark_covered, match_aspects
from double_miroir.app.research.outcomes import ResearchOutcome, classify_research_outcome
from double_miroir.app.research.recovery import RecoveryBundle, recover_from_sources
from double_miroir.app.research.sources import (
    DEFAULT_FAMILIES,
    diversify_query_plan,
    search_family,
)
from double_miroir.app.research.stop_criteria import evaluate_stop
from double_miroir.app.telemetry.costs import CostTracker
from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.domain.entities import (
    CoverageCellStatus,
    CoverageMatrix,
    ResearchBudget,
    ResearchContradiction,
    StopReason,
    WorkerKind,
    WorkerStatus,
)
from double_miroir.domain.errors import BudgetExceededError, PolicyDeniedError
from double_miroir.domain.permissions import assert_untrusted_payload
from double_miroir.workers.base import DurableWorkerStore


@dataclass
class DeepResearchResult:
    job_id: UUID
    question: str
    stop_reason: StopReason
    coverage: CoverageMatrix
    contradictions: list[ResearchContradiction] = field(default_factory=list)
    evidence_ids: list[UUID] = field(default_factory=list)
    families_used: list[str] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    cost: dict[str, Any] = field(default_factory=dict)
    checkpoints: int = 0
    untrusted: bool = True
    backend: str = "web_public"
    outcome: ResearchOutcome = ResearchOutcome.TERMINE
    project_id: UUID | None = None
    recovery: RecoveryBundle | None = None

    def build_recovery(self) -> RecoveryBundle:
        if self.recovery is None:
            self.recovery = recover_from_sources(
                self.question,
                self.sources,
                coverage=self.coverage,
                contradictions=self.contradictions,
            )
        return self.recovery

    def as_dict(self, *, compact: bool = True) -> dict[str, Any]:
        """Tool payload.

        compact=True (default): minimize tokens for the model — coverage sketch,
        automatic fact ledger (clips), residual only, fetch hint. Fat crawl stays
        in the evidence register / worker memory; pull spans via research.evidence.
        compact=False: full debug dump (harness / persistence).
        """
        bundle = self.build_recovery()
        if compact:
            cost = self.cost or {}
            return {
                "ok": True,
                "untrusted": True,
                "tool": "research.deep",
                "context_mode": "compact",
                "pertinence": "automatic",
                "job_id": str(self.job_id),
                "question": self.question,
                "stop_reason": self.stop_reason.value,
                "backend": self.backend,
                "families_used": self.families_used,
                "coverage": {
                    "ratio": self.coverage.coverage_ratio(),
                    "open_aspects": bundle.open_aspects,
                    "covered_aspects": bundle.covered_aspects,
                    "aspects": [
                        {"key": a.key, "label": a.label, "required": a.required}
                        for a in self.coverage.aspects
                        if a.required
                    ],
                },
                "fact_ledger": bundle.fact_ledger(),
                "for_llm": bundle.llm_residual_payload(compact=True),
                "fetch": {
                    "tool": "research.evidence",
                    "hint": "span_id ou source_id pour le texte d’un passage pertinent.",
                },
                "recovery_stats": {
                    "resolved_count": len(bundle.resolved),
                    "residual_count": len(bundle.residual),
                    "relevant_count": len(bundle.relevant_sources()),
                    "indexed_count": len(bundle.sources_index),
                    "dropped_noise": max(
                        0, len(bundle.sources_index) - len(bundle.relevant_sources())
                    ),
                },
                "cost": {
                    "queries_used": cost.get("queries_used"),
                    "cost_usd_used": cost.get("cost_usd_used"),
                    "steps_used": cost.get("steps_used"),
                },
                "checkpoints": self.checkpoints,
                "evidence_ids": [str(i) for i in self.evidence_ids[:32]],
                "outcome": self.outcome.value,
                "project_scoped": self.project_id is not None,
                "claims": [],  # affirmations only via evidence.cite
            }

        recovery = bundle.as_dict()
        return {
            "ok": True,
            "untrusted": True,
            "tool": "research.deep",
            "context_mode": "full",
            "pertinence": "automatic",
            "job_id": str(self.job_id),
            "question": self.question,
            "stop_reason": self.stop_reason.value,
            "outcome": self.outcome.value,
            "project_scoped": self.project_id is not None,
            "coverage_ratio": self.coverage.coverage_ratio(),
            "aspects": [
                {"key": a.key, "label": a.label, "required": a.required}
                for a in self.coverage.aspects
            ],
            "cells": [c.model_dump(mode="json") for c in self.coverage.cells],
            "contradictions": [c.model_dump(mode="json") for c in self.contradictions],
            "evidence_ids": [str(i) for i in self.evidence_ids],
            "families_used": self.families_used,
            "sources": self.sources,
            "deterministic": recovery["deterministic"],
            "for_llm": recovery["llm_residual"],
            "relevant_sources": recovery["relevant_sources"],
            "recovery_stats": recovery["stats"],
            "backend": self.backend,
            "cost": self.cost,
            "checkpoints": self.checkpoints,
            "claims": [],
        }


class DeepResearchService:
    """Orchestrates diversified search with durable worker checkpoints."""

    def __init__(
        self,
        *,
        evidence: EvidenceRegister | None = None,
        workers: DurableWorkerStore | None = None,
        cost_tracker: CostTracker | None = None,
        budget: ResearchBudget | None = None,
    ) -> None:
        self.evidence = evidence or EvidenceRegister()
        self.workers = workers or DurableWorkerStore()
        self.costs = cost_tracker or CostTracker()
        self.default_budget = budget or ResearchBudget()
        self._results: dict[UUID, DeepResearchResult] = {}
        self._contradictions: list[ResearchContradiction] = []
        self._cancelled: set[UUID] = set()

    def cancel(self, job_id: UUID) -> dict[str, Any]:
        """Mark a research job cancelled; durable trails stay readable."""
        self._cancelled.add(job_id)
        try:
            job = self.workers.get(job_id)
        except Exception:
            return {
                "ok": False,
                "untrusted": True,
                "tool": "research.cancel",
                "error": "unknown job",
                "outcome": ResearchOutcome.ANNULATION.value,
            }
        mem = dict(job.working_memory or {})
        mem["stop_reason"] = StopReason.CANCELLED.value
        mem["outcome"] = ResearchOutcome.ANNULATION.value
        terminal = job.status in {WorkerStatus.COMPLETED, WorkerStatus.CANCELLED}
        if not terminal:
            try:
                self.workers.cancel(job_id)
            except Exception:
                # Fall back to a non-terminal checkpoint stamp when cancel path rejects.
                if job.status not in {WorkerStatus.COMPLETED, WorkerStatus.CANCELLED}:
                    self.workers.checkpoint(
                        job_id,
                        working_memory=mem,
                        cost_usd_used=job.cost_usd_used,
                        steps_used=job.steps_used,
                        status=WorkerStatus.CHECKPOINTED,
                    )
            else:
                # Re-stamp working memory on the cancelled job via store update.
                job = self.workers.get(job_id)
                self._results.pop(job_id, None)
        cached = self._results.get(job_id)
        if cached is not None:
            cached.stop_reason = StopReason.CANCELLED
            cached.outcome = ResearchOutcome.ANNULATION
        return {
            "ok": True,
            "untrusted": True,
            "tool": "research.cancel",
            "job_id": str(job_id),
            "stop_reason": StopReason.CANCELLED.value,
            "outcome": ResearchOutcome.ANNULATION.value,
            "already_terminal": terminal,
            "checkpoint_count": len(self.workers.list_checkpoints(job_id)),
        }

    def run(
        self,
        question: str,
        *,
        run_id: UUID | None = None,
        profile_id: UUID | None = None,
        project_id: UUID | None = None,
        budget: ResearchBudget | None = None,
        families: list[str] | None = None,
        job_id: UUID | None = None,
        cancel_check: Any | None = None,
    ) -> DeepResearchResult:
        assert_untrusted_payload({"query": question}, source="research.deep")
        budget = (budget or self.default_budget).model_copy(deep=True)
        controller = ResearchCostController(budget, cost_tracker=self.costs, run_id=run_id)

        proposed_plan = diversify_query_plan(question, families=families or list(DEFAULT_FAMILIES))
        if job_id is not None:
            job = self.workers.get(job_id)
            if (job.profile_id, job.project_id) != (profile_id, project_id):
                raise PolicyDeniedError("Research job is outside the authorized scope")
            if job.goal != question:
                raise PolicyDeniedError("Resume must use the original research question")
            if job.status is WorkerStatus.COMPLETED:
                cached = self.get_result(job_id)
                if cached is not None:
                    return cached
                raise PolicyDeniedError("Completed research result unavailable")
            job = self.workers.resume(job_id)
            matrix = CoverageMatrix.model_validate(job.working_memory.get("matrix") or {})
            if not matrix.aspects:
                matrix = empty_matrix(question, job_id=job.id)
            plan_offset = int(job.working_memory.get("plan_offset", 0))
            evidence_ids = [UUID(x) for x in job.working_memory.get("evidence_ids", [])]
            families_used = list(job.working_memory.get("families_used", []))
            claim_rows = list(job.working_memory.get("claim_rows", []))
            controller.budget.queries_used = int(job.working_memory.get("queries_used", 0))
            controller.budget.steps_used = job.steps_used
            controller.budget.cost_usd_used = job.cost_usd_used
            controller.budget.no_progress_streak = int(
                job.working_memory.get("no_progress_streak", 0)
            )
        else:
            job = self.workers.create(
                kind=WorkerKind.RESEARCH,
                goal=question,
                run_id=run_id,
                profile_id=profile_id,
                project_id=project_id,
                working_memory={"plan": proposed_plan},
            )
            job = self.workers.resume(job.id)
            matrix = empty_matrix(question, job_id=job.id)
            plan_offset = 0
            evidence_ids = []
            families_used = []
            claim_rows = []

        plan = list(job.working_memory.get("plan") or proposed_plan)
        stop_reason: StopReason | None = None
        checkpoints = job.checkpoint_seq
        resumable = False
        source_rows: list[dict[str, Any]] = list(job.working_memory.get("source_rows") or [])

        while plan_offset < len(plan):
            cancelled_now = job.id in self._cancelled or (
                callable(cancel_check) and bool(cancel_check())
            )
            stop_reason = evaluate_stop(
                controller.budget,
                matrix,
                cancelled=cancelled_now,
                new_evidence_count=1,  # evaluated after each step via streak
            )
            # Only honor coverage/cost/cancel stops here; NO_PROGRESS checked after step.
            if stop_reason in {
                StopReason.COVERAGE_MET,
                StopReason.MAX_COST,
                StopReason.MAX_QUERIES,
                StopReason.MAX_STEPS,
                StopReason.CANCELLED,
            }:
                resumable = stop_reason not in {
                    StopReason.COVERAGE_MET,
                    StopReason.CANCELLED,
                }
                break

            step = plan[plan_offset]
            family = str(step["family"])
            query = str(step["query"])

            try:
                controller.authorize_query(estimated_cost=QUERY_COST_USD)
            except BudgetExceededError as exc:
                stop_reason = ResearchCostController.stop_from_error(exc)
                resumable = True
                # Persist progress; leave job checkpointed so a higher budget can resume.
                break

            new_hits = 0
            seen_uris = set(job.working_memory.get("seen_uris", []))
            for source, span in search_family(
                family,
                query,
                profile_id=profile_id,
                project_id=project_id,
            ):
                # Repeated page: same URI consulted once per job.
                uri_key = (source.uri or "").rstrip("/")
                if uri_key in seen_uris or source.uri in seen_uris:
                    continue
                # Consulted only — no automatic citation / claim.
                entry = self.evidence.record(
                    source=source,
                    span=span,
                    run_id=run_id,
                    tool_name="research.deep",
                    claim="",
                )
                evidence_ids.append(entry.id)
                seen_uris.add(source.uri)
                if uri_key:
                    seen_uris.add(uri_key)
                job.working_memory["seen_uris"] = list(seen_uris)
                if family not in families_used:
                    families_used.append(family)
                new_hits += 1
                meta = source.metadata or {}
                source_rows.append(
                    {
                        "uri": source.uri,
                        "title": source.title,
                        "excerpt": span.text[:500],
                        "retrieved_at": source.retrieved_at.isoformat(),
                        "locator": span.locator,
                        "source_id": str(source.id),
                        "span_id": str(span.id),
                        "citation_id": None,
                        "evidence_id": str(entry.id),
                        "family": meta.get("family") or family,
                        "provider": meta.get("provider"),
                        "stub": bool(meta.get("stub")),
                        "depth": meta.get("depth"),
                        "from_uri": meta.get("from_uri"),
                        "project_id": str(project_id) if project_id else None,
                        "untrusted": True,
                        "role": "consulted",
                    }
                )

                for aspect in match_aspects(span.text, matrix.aspects):
                    matrix = mark_covered(
                        matrix,
                        aspect_key=aspect.key,
                        source_id=source.id,
                        span_id=span.id,
                        status=CoverageCellStatus.COVERED,
                        note=f"query={query}",
                    )
                claim_rows.append(
                    {
                        "source_id": str(source.id),
                        "span_id": str(span.id),
                        "text": span.text,
                    }
                )

            controller.record_query(cost_usd=QUERY_COST_USD)
            plan_offset += 1
            controller.record_progress(new_evidence=new_hits)

            # Detect contradictions among collected consulted texts.
            span_triples = []
            for row in claim_rows:
                try:
                    span = self.evidence.get_span(UUID(row["span_id"]))
                    span_triples.append((UUID(row["source_id"]), span, row["text"]))
                except Exception:
                    continue
            fresh = find_contradictions(
                span_triples, job_id=job.id, aspect_key="aspect:overall"
            )
            # Keep unique by claim pair text.
            existing_keys = {
                (c.claim_a, c.claim_b, str(c.source_id_a), str(c.source_id_b))
                for c in self._contradictions
                if c.job_id == job.id
            }
            for c in fresh:
                key = (c.claim_a, c.claim_b, str(c.source_id_a), str(c.source_id_b))
                if key not in existing_keys:
                    self._contradictions.append(c)
                    # Mark contradicted cells when applicable.
                    matrix = mark_covered(
                        matrix,
                        aspect_key=c.aspect_key or "aspect:overall",
                        source_id=c.source_id_a,
                        span_id=c.span_id_a,
                        status=CoverageCellStatus.CONTRADICTED,
                        note="contradiction detected",
                    )

            mem = {
                "matrix": matrix.model_dump(mode="json"),
                "plan": plan,
                "plan_offset": plan_offset,
                "evidence_ids": [str(i) for i in evidence_ids],
                "families_used": families_used,
                "claim_rows": claim_rows,
                "source_rows": source_rows,
                "queries_used": controller.budget.queries_used,
                "no_progress_streak": controller.budget.no_progress_streak,
                "seen_uris": list(job.working_memory.get("seen_uris", [])),
                "project_id": str(project_id) if project_id else None,
            }
            cp = self.workers.checkpoint(
                job.id,
                working_memory=mem,
                cost_usd_used=controller.budget.cost_usd_used,
                steps_used=controller.budget.steps_used,
                status=WorkerStatus.CHECKPOINTED,
            )
            checkpoints = cp.seq
            job = self.workers.resume(job.id)

            cancelled_now = job.id in self._cancelled or (
                callable(cancel_check) and bool(cancel_check())
            )
            stop_reason = evaluate_stop(
                controller.budget,
                matrix,
                cancelled=cancelled_now,
                new_evidence_count=new_hits,
            )
            if stop_reason is not None:
                resumable = stop_reason not in {
                    StopReason.COVERAGE_MET,
                    StopReason.COMPLETE,
                    StopReason.CANCELLED,
                }
                break

        if stop_reason is None:
            stop_reason = StopReason.COMPLETE
            resumable = False

        contradictions = [c for c in self._contradictions if c.job_id == job.id]
        used_public = "web_public" in families_used
        used_stub_only = bool(families_used) and not used_public and any(
            r.get("stub") for r in source_rows
        )
        outcome = classify_research_outcome(
            stop_reason,
            source_count=len(source_rows),
        )
        # Partial: budget/no-progress with some sources, or coverage incomplete stop.
        if (
            outcome is ResearchOutcome.BUDGET
            and source_rows
            and stop_reason is StopReason.NO_PROGRESS
        ):
            # Keep budget for hard ceilings; soft no-progress with hits = partielle.
            outcome = ResearchOutcome.PARTIELLE
        result = DeepResearchResult(
            job_id=job.id,
            question=question,
            stop_reason=stop_reason,
            coverage=matrix,
            contradictions=contradictions,
            evidence_ids=evidence_ids,
            families_used=families_used,
            sources=list(source_rows),
            cost=controller.snapshot(),
            checkpoints=checkpoints,
            backend="web_public" if used_public else ("stub" if used_stub_only else "mixed"),
            outcome=outcome,
            project_id=project_id,
        )
        result.build_recovery()
        final_mem = {
            "matrix": matrix.model_dump(mode="json"),
            "plan": plan,
            "plan_offset": plan_offset,
            "evidence_ids": [str(i) for i in evidence_ids],
            "families_used": families_used,
            "claim_rows": claim_rows,
            "source_rows": source_rows,
            "queries_used": controller.budget.queries_used,
            "no_progress_streak": controller.budget.no_progress_streak,
            "seen_uris": list(job.working_memory.get("seen_uris", [])),
            "stop_reason": stop_reason.value,
            "outcome": outcome.value,
            "backend": result.backend,
            "contradictions": [c.model_dump(mode="json") for c in contradictions],
            "cost": result.cost,
            "project_id": str(project_id) if project_id else None,
        }
        if stop_reason is StopReason.CANCELLED:
            self.workers.checkpoint(
                job.id,
                working_memory=final_mem,
                cost_usd_used=controller.budget.cost_usd_used,
                steps_used=controller.budget.steps_used,
                status=WorkerStatus.CHECKPOINTED,
            )
        elif resumable:
            self.workers.checkpoint(
                job.id,
                working_memory=final_mem,
                cost_usd_used=controller.budget.cost_usd_used,
                steps_used=controller.budget.steps_used,
                status=WorkerStatus.CHECKPOINTED,
            )
        else:
            self.workers.complete(
                job.id,
                result=result.as_dict(compact=False),
                working_memory=final_mem,
            )
        self._results[job.id] = result
        return result

    def status(self, job_id: UUID, *, compact: bool = True) -> dict[str, Any]:
        job = self.workers.get(job_id)
        result = self.get_result(job_id)
        payload: dict[str, Any] = {
            "ok": True,
            "untrusted": True,
            "tool": "research.status",
            "context_mode": "compact" if compact else "full",
            "job": {
                "id": str(job.id),
                "status": job.status.value if hasattr(job.status, "value") else str(job.status),
                "kind": job.kind.value if hasattr(job.kind, "value") else str(job.kind),
                "checkpoint_seq": job.checkpoint_seq,
                "goal": job.goal,
            },
            "checkpoint_count": len(self.workers.list_checkpoints(job_id)),
        }
        if not compact:
            payload["job"] = job.model_dump(mode="json")
            payload["checkpoints"] = [
                c.model_dump(mode="json") for c in self.workers.list_checkpoints(job_id)
            ]
        if result is not None:
            payload["result"] = result.as_dict(compact=compact)
        return payload

    def evidence_payload(
        self,
        *,
        span_id: UUID | None = None,
        source_id: UUID | None = None,
        max_chars: int = 2_000,
    ) -> dict[str, Any]:
        """On-demand span/source text — keeps deep research turns slim."""
        if span_id is None and source_id is None:
            return {
                "ok": False,
                "untrusted": True,
                "tool": "research.evidence",
                "error": "span_id or source_id required",
            }
        try:
            if span_id is not None:
                span = self.evidence.get_span(span_id)
                source = self.evidence.get_source(span.source_id)
                text = span.text or ""
                truncated = len(text) > max_chars
                return {
                    "ok": True,
                    "untrusted": True,
                    "tool": "research.evidence",
                    "span_id": str(span.id),
                    "source_id": str(source.id),
                    "uri": source.uri,
                    "title": source.title,
                    "locator": span.locator,
                    "text": text[:max_chars],
                    "truncated": truncated,
                    "metadata": source.metadata,
                }
            source = self.evidence.get_source(source_id)  # type: ignore[arg-type]
            spans = self.evidence.list_spans_for_source(source.id)
            clips = []
            for sp in spans[:8]:
                clips.append(
                    {
                        "span_id": str(sp.id),
                        "locator": sp.locator,
                        "text": (sp.text or "")[: max(200, max_chars // 4)],
                    }
                )
            return {
                "ok": True,
                "untrusted": True,
                "tool": "research.evidence",
                "source_id": str(source.id),
                "uri": source.uri,
                "title": source.title,
                "spans": clips,
                "metadata": source.metadata,
            }
        except Exception as exc:  # noqa: BLE001 — surface as tool error
            return {
                "ok": False,
                "untrusted": True,
                "tool": "research.evidence",
                "error": str(exc),
            }

    def get_result(self, job_id: UUID) -> DeepResearchResult | None:
        cached = self._results.get(job_id)
        if cached is not None:
            return cached
        job = self.workers.get(job_id)
        mem = job.working_memory or {}
        if not mem.get("stop_reason") or not mem.get("matrix"):
            return None
        cancelled = job.status is WorkerStatus.CANCELLED
        return DeepResearchResult(
            job_id=job.id, question=job.goal,
            stop_reason=StopReason.CANCELLED if cancelled else StopReason(mem["stop_reason"]),
            coverage=CoverageMatrix.model_validate(mem["matrix"]),
            contradictions=[ResearchContradiction.model_validate(c)
                            for c in mem.get("contradictions", [])],
            evidence_ids=[UUID(x) for x in mem.get("evidence_ids", [])],
            families_used=list(mem.get("families_used", [])),
            sources=list(mem.get("source_rows", [])),
            cost=dict(mem.get("cost") or {}),
            checkpoints=job.checkpoint_seq,
            backend=str(mem.get("backend") or "mixed"),
            outcome=ResearchOutcome.ANNULATION if cancelled else ResearchOutcome(mem["outcome"]),
            project_id=job.project_id,
        )
