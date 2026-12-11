"""Deep durable research service — coverage, evidence, contradictions, stop/cost."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from double_miroir.app.research.contradictions import find_contradictions
from double_miroir.app.research.cost_controls import QUERY_COST_USD, ResearchCostController
from double_miroir.app.research.coverage import empty_matrix, mark_covered
from double_miroir.app.research.investigation import (
    aspects_for, matched_aspects, canonical_url, content_digest, duplicate_text,
    assessment, coverage_ready, next_step, source_quality, ENGINE_TRACE, CANCEL_CHECK,
)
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
    investigation: dict[str, Any] = field(default_factory=dict)
    query_log: list[dict[str, Any]] = field(default_factory=list)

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
        report = self.investigation or assessment(self.coverage, self.sources, self.contradictions)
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
                    "ratio": report["diversity_ratio"],
                    "candidate_ratio": report["candidate_ratio"],
                    "read_ratio": report["read_ratio"],
                    "open_aspects": [f["key"] for f in report["facets"] if f["status"] != "diverse_candidates"],
                    "covered_aspects": bundle.covered_aspects,
                    "aspects": [
                        {"key": a.key, "label": a.label, "required": a.required}
                        for a in self.coverage.aspects
                        if a.required
                    ],
                },
                "investigation": report,
                "query_summary": [{"family": q["family"], "gap": q["gap"], "status": q["status"],
                                   "new_relevant": q["new_relevant"]} for q in self.query_log[-12:]],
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
            "coverage_ratio": report["diversity_ratio"],
            "candidate_coverage_ratio": report["candidate_ratio"],
            "investigation": report,
            "query_log": self.query_log,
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
        search_fn: Any | None = None,
    ) -> None:
        self.evidence = evidence or EvidenceRegister()
        self.workers = workers or DurableWorkerStore()
        self.costs = cost_tracker or CostTracker()
        self.default_budget = budget or ResearchBudget()
        self._results: dict[UUID, DeepResearchResult] = {}
        self._cancelled: set[UUID] = set()
        self.cancel_run_check = None
        self.plan_advisor = None
        self.search_fn = search_fn

    def cancel(self, job_id: UUID) -> dict[str, Any]:
        """Mark a research job cancelled; durable trails stay readable."""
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
        if job.status is WorkerStatus.COMPLETED:
            result = self.get_result(job_id)
            return {"ok": False, "untrusted": True, "tool": "research.cancel",
                    "job_id": str(job_id), "already_terminal": True, "error": "job_already_completed",
                    "outcome": result.outcome.value if result is not None else "termine"}
        self._cancelled.add(job_id)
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

        chosen_families = list(dict.fromkeys(families or DEFAULT_FAMILIES))
        proposed_plan = diversify_query_plan(question, families=chosen_families)
        facets = aspects_for(question)
        planning = {"mode": "host_deterministic", "accepted": 0}
        if (job_id is None and run_id is not None and callable(self.plan_advisor)
                and budget.max_queries > 1 and budget.max_steps > 1):
            try:
                from double_miroir.app.research.investigation import merge_plan
                advice = self.plan_advisor(run_id, question, chosen_families,
                                           proposed_plan, budget)
                proposed_plan, accepted = merge_plan(question, chosen_families, facets,
                                                      proposed_plan, advice)
                planning = {"mode": "hybrid" if accepted else "host_deterministic",
                            "accepted": accepted}
            except Exception:
                planning["fallback"] = "planner_unavailable"
        if job_id is not None:
            job = self.workers.get(job_id)
            if (job.profile_id, job.project_id) != (profile_id, project_id):
                raise PolicyDeniedError("Research job is outside the authorized scope")
            if job.goal != question:
                raise PolicyDeniedError("Resume must use the original research question")
            if job.status in {WorkerStatus.COMPLETED, WorkerStatus.CANCELLED}:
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
                working_memory={"plan": proposed_plan, "planning": planning},
            )
            job = self.workers.resume(job.id)
            matrix = empty_matrix(question, job_id=job.id, aspects=facets)
            plan_offset = 0
            evidence_ids = []
            families_used = []
            claim_rows = []

        plan = list(job.working_memory.get("plan") or proposed_plan)
        stop_reason: StopReason | None = None
        checkpoints = job.checkpoint_seq
        resumable = False
        source_rows: list[dict[str, Any]] = list(job.working_memory.get("source_rows") or [])
        query_log = list(job.working_memory.get("query_log") or [])
        planning = dict(job.working_memory.get("planning") or planning)
        contradictions = [ResearchContradiction.model_validate(c)
                          for c in job.working_memory.get("contradictions", [])]
        seen_uris = {canonical_url(str(r.get("uri") or "")) for r in source_rows}
        report = assessment(matrix, source_rows, contradictions)

        def cancelled():
            return (job.id in self._cancelled or
                    self.workers.get(job.id).status is WorkerStatus.CANCELLED or
                    (callable(cancel_check) and bool(cancel_check())) or
                    (run_id is not None and callable(self.cancel_run_check)
                     and bool(self.cancel_run_check(run_id))))

        while plan_offset < len(plan):
            stop_reason = StopReason.CANCELLED if cancelled() else controller.budget.would_exceed()
            if stop_reason is None and coverage_ready(report, controller.budget.min_coverage):
                stop_reason = StopReason.COVERAGE_MET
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

            selected = next_step(plan, plan_offset, report)
            plan[plan_offset], plan[selected] = plan[selected], plan[plan_offset]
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
            relevant_hits = 0
            duplicate_hits = 0
            failed = False
            trace = []
            token = ENGINE_TRACE.set(trace)
            cancel_token = CANCEL_CHECK.set(cancelled)
            try:
                rows = (self.search_fn or search_family)(family, query, profile_id=profile_id, project_id=project_id)
            except Exception:
                rows = []
                failed = True
            finally:
                ENGINE_TRACE.reset(token)
                CANCEL_CHECK.reset(cancel_token)
            controller.record_query(cost_usd=QUERY_COST_USD)
            for source, span in rows:
                if cancelled():
                    break
                uri_key = canonical_url(source.uri or "")
                if not uri_key or not span.text.strip():
                    continue
                if uri_key in seen_uris or duplicate_text(span.text, claim_rows):
                    duplicate_hits += 1
                    continue
                if family in {"corpus", "web", "connector"}:
                    source.metadata = {**(source.metadata or {}), "stub": True}
                hits = matched_aspects(span.text, matrix.aspects)
                relevant_hits += int(bool(hits) and not source.metadata.get("stub"))
                source.metadata = {**(source.metadata or {}),
                                   "content_digest": content_digest(span.text),
                                   "canonical_uri": uri_key}
                # Consulted only — no automatic citation / claim.
                entry = self.evidence.record(
                    source=source,
                    span=span,
                    run_id=run_id,
                    tool_name="research.deep",
                    claim="",
                )
                evidence_ids.append(entry.id)
                seen_uris.add(uri_key)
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
                        "content_digest": content_digest(span.text),
                        "canonical_uri": uri_key,
                        "matched_aspects": [a.key for a in hits],
                    }
                )

                for aspect in hits:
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

            plan_offset += 1
            statuses = [item["status"] for item in trace]
            query_status = ("unavailable" if failed or (statuses and all(x=="unavailable" for x in statuses))
                            else "hits" if rows else "empty")
            query_log.append({"family": family, "query": query, "gap": step.get("gap", ""),
                              "status": query_status, "engine_trace": trace,
                              "new_sources": new_hits, "new_relevant": relevant_hits,
                              "duplicates": duplicate_hits})
            controller.record_progress(new_evidence=relevant_hits if family == "web_public" else new_hits)

            # Detect contradictions among collected consulted texts.
            span_triples = []
            real_ids = {r["source_id"] for r in source_rows
                        if source_quality(r) != "demo" and r.get("matched_aspects")}
            for row in claim_rows:
                if row["source_id"] not in real_ids:
                    continue
                try:
                    span = self.evidence.get_span(UUID(row["span_id"]))
                    span_triples.append((UUID(row["source_id"]), span, row["text"][:1500]))
                except Exception:
                    continue
            fresh = find_contradictions(
                span_triples, job_id=job.id, aspect_key="aspect:overall"
            )
            # Keep unique by claim pair text.
            existing_keys = {
                (c.claim_a, c.claim_b, str(c.source_id_a), str(c.source_id_b))
                for c in contradictions
            }
            for c in fresh:
                key = (c.claim_a, c.claim_b, str(c.source_id_a), str(c.source_id_b))
                if key not in existing_keys:
                    contradictions.append(c)
                    # Mark contradicted cells when applicable.
                    matrix = mark_covered(
                        matrix,
                        aspect_key=c.aspect_key or "aspect:overall",
                        source_id=c.source_id_a,
                        span_id=c.span_id_a,
                        status=CoverageCellStatus.CONTRADICTED,
                        note="contradiction detected",
                    )

            report = assessment(matrix, source_rows, contradictions)
            mem = {
                "matrix": matrix.model_dump(mode="json"),
                "investigation": report,
                "query_log": query_log,
                "planning": planning,
                "contradictions": [c.model_dump(mode="json") for c in contradictions],
                "plan": plan,
                "plan_offset": plan_offset,
                "evidence_ids": [str(i) for i in evidence_ids],
                "families_used": families_used,
                "claim_rows": claim_rows,
                "source_rows": source_rows,
                "queries_used": controller.budget.queries_used,
                "no_progress_streak": controller.budget.no_progress_streak,
                "seen_uris": sorted(seen_uris),
                "project_id": str(project_id) if project_id else None,
            }
            if self.workers.get(job.id).status is WorkerStatus.CANCELLED:
                stop_reason = StopReason.CANCELLED
                break
            cp = self.workers.checkpoint(
                job.id,
                working_memory=mem,
                cost_usd_used=controller.budget.cost_usd_used,
                steps_used=controller.budget.steps_used,
                status=WorkerStatus.CHECKPOINTED,
            )
            checkpoints = cp.seq
            job = self.workers.resume(job.id)

            stop_reason = StopReason.CANCELLED if cancelled() else None
            if stop_reason is None and coverage_ready(report, controller.budget.min_coverage):
                stop_reason = StopReason.COVERAGE_MET
            if stop_reason is None:
                stop_reason = controller.budget.would_exceed(extra_queries=1, extra_steps=1, extra_cost=QUERY_COST_USD)
            if (stop_reason is None and controller.budget.no_progress_streak >= controller.budget.max_no_progress_steps):
                stop_reason = StopReason.NO_PROGRESS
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

        report = assessment(matrix, source_rows, contradictions)
        used_public = any(source_quality(r) != "demo" and
                          str(r.get("uri") or "").startswith(("http://","https://")) for r in source_rows)
        used_stub_only = bool(source_rows) and not used_public
        real_rows = [r for r in source_rows if source_quality(r) != "demo"]
        relevant_rows = [r for r in real_rows if r.get("matched_aspects")]
        web_log = [q for q in query_log if q["family"] in {"web_public", "web_crawl"}]
        engine_down = bool(web_log and all(q["status"]=="unavailable" for q in web_log))
        detail = ("engine_unavailable" if engine_down and not real_rows else
                  "demo_only" if used_stub_only else "no_sources" if not real_rows else
                  "no_relevant_sources" if not relevant_rows else
                  "insufficient_diversity_or_unresolved_gaps" if not coverage_ready(report, controller.budget.min_coverage)
                  else "candidate_coverage_met")
        report.update(detail=detail, planning=planning, live_source_count=len(real_rows),
                      relevant_source_count=len(relevant_rows), consulted_count=len(source_rows),
                      engine_unavailable=engine_down)
        outcome = classify_research_outcome(stop_reason, source_count=len(relevant_rows))
        if stop_reason not in {StopReason.CANCELLED, StopReason.MAX_COST, StopReason.MAX_QUERIES, StopReason.MAX_STEPS}:
            if not relevant_rows:
                outcome = ResearchOutcome.AUCUNE_SOURCE
            elif not coverage_ready(report, controller.budget.min_coverage):
                outcome = ResearchOutcome.PARTIELLE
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
            investigation=report,
            query_log=query_log,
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
            "seen_uris": sorted(seen_uris),
            "investigation": report,
            "query_log": query_log,
            "planning": planning,
            "stop_reason": stop_reason.value,
            "outcome": outcome.value,
            "backend": result.backend,
            "contradictions": [c.model_dump(mode="json") for c in contradictions],
            "cost": result.cost,
            "project_id": str(project_id) if project_id else None,
        }
        if stop_reason is StopReason.CANCELLED:
            if self.workers.get(job.id).status is not WorkerStatus.CANCELLED:
                self.workers.checkpoint(
                    job.id, working_memory=final_mem,
                    cost_usd_used=controller.budget.cost_usd_used,
                    steps_used=controller.budget.steps_used, status=WorkerStatus.CHECKPOINTED)
                self.workers.cancel(job.id)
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
            # max_chars is a total text budget, not eight independently
            # sized excerpts. Preserve offsets and indicate missing tails.
            remaining = max(0, int(max_chars))
            selected = spans[:8]
            for i, sp in enumerate(selected):
                if remaining <= 0:
                    break
                text = sp.text or ""
                limit = max(1, remaining // (len(selected)-i))
                clip = text[:limit]
                remaining -= len(clip)
                clips.append({"span_id": str(sp.id), "locator": sp.locator,
                              "text": clip, "truncated": len(clip)<len(text)})
            return {
                "ok": True,
                "untrusted": True,
                "tool": "research.evidence",
                "source_id": str(source.id),
                "uri": source.uri,
                "title": source.title,
                "spans": clips,
                "truncated": len(clips)<len(spans) or any(row["truncated"] for row in clips),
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
        job = self.workers.get(job_id)
        cached = self._results.get(job_id)
        if cached is not None and job.status is not WorkerStatus.CANCELLED:
            return cached
        mem = job.working_memory or {}
        cancelled = job.status is WorkerStatus.CANCELLED
        if not mem.get("matrix") or (not mem.get("stop_reason") and not cancelled):
            return cached if cancelled else None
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
            investigation=dict(mem.get("investigation") or {}),
            query_log=list(mem.get("query_log") or []),
        )
