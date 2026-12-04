"""Phases corpus distinctes sous budget (étape 11.2).

Templates catalog `corpus.select` / `corpus.batch` / `corpus.synthesize` /
`verify.claims` = phases métriquées séparées. L'hôte contrôle révisions,
statuts et compteurs — un résultat modèle ne forge pas ces champs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import UUID, uuid4

from double_miroir.app.prompt.catalog import get_template
from double_miroir.app.prompt.structured import parse_structured_json
from double_miroir.domain.errors import IsolationError, PolicyDeniedError


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


PHASE_ORDER = (
    "corpus.select",
    "corpus.batch",
    "corpus.synthesize",
    "verify.claims",
)


@dataclass
class PhaseMetric:
    phase_id: str
    template_version: str
    template_fingerprint: str
    started_at: datetime
    finished_at: datetime | None = None
    ok: bool = False
    budget_chars: int = 0
    used_chars: int = 0
    resume_cursor: str | None = None
    stop_reason: str = ""
    host_controlled: dict[str, Any] = field(default_factory=dict)
    model_payload: Any = None
    rejected_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "phase_id": self.phase_id,
            "template_version": self.template_version,
            "template_fingerprint": self.template_fingerprint,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "ok": self.ok,
            "budget_chars": self.budget_chars,
            "used_chars": self.used_chars,
            "resume_cursor": self.resume_cursor,
            "stop_reason": self.stop_reason,
            "host_controlled": self.host_controlled,
            "rejected_reason": self.rejected_reason,
        }


@dataclass
class PhasePlanResult:
    run_id: UUID
    profile_id: UUID
    project_id: UUID | None
    question: str
    skipped_llm: bool
    phases: list[PhaseMetric]
    observations: list[dict[str, Any]]
    synthesis: dict[str, Any]
    claim_verdicts: list[dict[str, Any]]
    coverage: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": str(self.run_id),
            "profile_id": str(self.profile_id),
            "project_id": str(self.project_id) if self.project_id else None,
            "question": self.question,
            "skipped_llm": self.skipped_llm,
            "phases": [p.to_dict() for p in self.phases],
            "observations": self.observations,
            "synthesis": self.synthesis,
            "claim_verdicts": self.claim_verdicts,
            "coverage": self.coverage,
        }


# Optional LLM callable: (template_id, prompt) -> str
LlmFn = Callable[[str, str], str]


class CorpusPhaseRunner:
    """Run select → batch → synthesize → claim-verify as distinct budgeted phases."""

    def __init__(self, corpus: Any, *, llm: LlmFn | None = None) -> None:
        self.corpus = corpus
        self.llm = llm

    def run(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID | None,
        question: str,
        claims: list[dict[str, Any]] | None = None,
        mode: str = "targeted",
        budget_chars: int = 8_000,
        resume_cursor: str | None = None,
        batch_size: int | None = None,
        force_llm_phases: bool = False,
        selected_source_ids: list[str] | None = None,
    ) -> PhasePlanResult:
        if actor != profile_id:
            raise IsolationError("Corpus phases ACL")
        run_id = uuid4()
        phases: list[PhaseMetric] = []

        # Host ledger first — coverage/status from code, not model.
        report = self.corpus.synthesize(
            actor=actor,
            profile_id=profile_id,
            project_id=project_id,
            question=question,
            mode=mode,
            budget_chars=budget_chars,
            resume_cursor=resume_cursor,
            batch_size=batch_size,
            selected_source_ids=selected_source_ids,
        )
        coverage = report.to_dict() if hasattr(report, "to_dict") else dict(report)
        host_passages = [
            {
                "passage_id": h.get("entry_id") or h.get("source_id"),
                "revision": h.get("digest") or h.get("revision"),
                "text": h.get("text") or "",
                "title": h.get("title") or "",
                "path": h.get("path") or "",
                "source_id": h.get("source_id") or "",
            }
            for h in (coverage.get("hits") or [])
        ]
        allowed_revisions = {
            str(p["revision"]) for p in host_passages if p.get("revision")
        }
        allowed_passage_ids = {
            str(p["passage_id"]) for p in host_passages if p.get("passage_id")
        }

        # Exact host match → skip four LLM calls (brief 11.2).
        exact = self._exact_host_answer(question, host_passages)
        skipped = exact is not None and not force_llm_phases and mode!="exhaustive"

        # --- Phase select ---
        select_m = self._start_phase("corpus.select", budget_chars)
        observations: list[dict[str, Any]] = []
        if skipped and exact is not None:
            observations = [exact]
            select_m.ok = True
            select_m.stop_reason = "host_exact_passage"
            select_m.host_controlled = {
                "observations": observations,
                "skipped_llm": True,
            }
        else:
            observations = self._phase_select(
                select_m, question=question, passages=host_passages, allowed=allowed_revisions
            )
        self._finish(select_m)
        phases.append(select_m)

        # --- Phase batch ---
        batch_m = self._start_phase("corpus.batch", budget_chars)
        batch_rows: list[dict[str, Any]] = []
        if skipped:
            batch_rows = [
                {
                    "document_id": o.get("passage_id"),
                    "revision": o.get("revision"),
                    "criteria": [question],
                    "facts": [o.get("proposition")],
                    "status": "traité avec preuve",
                }
                for o in observations
            ]
            batch_m.ok = True
            batch_m.stop_reason = "host_exact_passage"
            batch_m.host_controlled = {"documents": batch_rows, "skipped_llm": True}
        else:
            batch_rows = self._phase_batch(
                batch_m,
                question=question,
                passages=host_passages,
                doc_statuses=coverage.get("document_statuses") or [],
                allowed_ids=allowed_passage_ids,
                allowed_revs=allowed_revisions,
            )
        batch_m.resume_cursor = coverage.get("resume_cursor")
        self._finish(batch_m)
        phases.append(batch_m)

        # --- Phase synthesize ---
        synth_m = self._start_phase("corpus.synthesize", budget_chars)
        synthesis: dict[str, Any]
        if skipped and exact is not None:
            synthesis = {
                "answer": exact.get("proposition") or exact.get("text") or "",
                "passage_ids": [exact.get("passage_id")],
                "revisions": [exact.get("revision")],
                "coverage_ratio": coverage.get("coverage_ratio"),
                "limits": coverage.get("gaps") or [],
                "authority": "partial" if coverage.get("partial") else "established",
            }
            synth_m.ok = True
            synth_m.stop_reason = "host_exact_passage"
            synth_m.host_controlled = {"synthesis": synthesis, "skipped_llm": True}
        else:
            synthesis = self._phase_synthesize(
                synth_m,
                question=question,
                observations=observations,
                coverage=coverage,
                allowed_revs=allowed_revisions,
            )
        # Host overwrites coverage fields from code ledger.
        synthesis["coverage_ratio"] = coverage.get("coverage_ratio")
        synthesis["document_coverage_ratio"] = coverage.get("document_coverage_ratio")
        synthesis["partial"] = coverage.get("partial")
        synthesis["stop_reason"] = coverage.get("stop_reason")
        self._finish(synth_m)
        phases.append(synth_m)

        # --- Phase claim verify ---
        verify_m = self._start_phase("verify.claims", budget_chars)
        claim_list = claims or []
        if not claim_list and exact is not None:
            claim_list = [
                {
                    "id": "auto-0",
                    "text": exact.get("proposition") or question,
                }
            ]
        verdicts = self._phase_verify(
            verify_m,
            claims=claim_list,
            passages=host_passages,
            allowed_ids=allowed_passage_ids,
            allowed_revs=allowed_revisions,
            skipped=skipped,
        )
        self._finish(verify_m)
        phases.append(verify_m)

        return PhasePlanResult(
            run_id=run_id,
            profile_id=profile_id,
            project_id=project_id,
            question=question,
            skipped_llm=skipped,
            phases=phases,
            observations=observations,
            synthesis=synthesis,
            claim_verdicts=verdicts,
            coverage={
                "coverage_ratio": coverage.get("coverage_ratio"),
                "document_coverage_ratio": coverage.get("document_coverage_ratio"),
                "documents_processed": coverage.get("documents_processed"),
                "documents_total": coverage.get("documents_total"),
                "partial": coverage.get("partial"),
                "resume_cursor": coverage.get("resume_cursor"),
                "stop_reason": coverage.get("stop_reason"),
                "gaps": coverage.get("gaps") or [],
            },
        )

    def _start_phase(self, phase_id: str, budget_chars: int) -> PhaseMetric:
        tmpl = get_template(phase_id)
        return PhaseMetric(
            phase_id=phase_id,
            template_version=tmpl.version,
            template_fingerprint=tmpl.fingerprint,
            started_at=_utcnow(),
            budget_chars=budget_chars,
        )

    def _finish(self, metric: PhaseMetric) -> None:
        metric.finished_at = _utcnow()

    def _exact_host_answer(
        self, question: str, passages: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        q = (question or "").strip().lower()
        if not q:
            return None
        for p in passages:
            text = str(p.get("text") or "")
            if not text:
                continue
            # Exact substring or KEY= style token from question present verbatim.
            if q in text.lower():
                return {
                    "criterion": question,
                    "proposition": text.strip().splitlines()[0][:240],
                    "passage_id": p.get("passage_id"),
                    "revision": p.get("revision"),
                    "kind": "observation",
                    "text": text[:500],
                }
            tokens = [t for t in q.replace("=", " ").split() if len(t) >= 3]
            if tokens and q in text.lower():
                return {
                    "criterion": question,
                    "proposition": text.strip().splitlines()[0][:240],
                    "passage_id": p.get("passage_id"),
                    "revision": p.get("revision"),
                    "kind": "observation",
                    "text": text[:500],
                }
        return None

    def _call_llm(self, phase_id: str, user_payload: dict[str, Any]) -> Any | None:
        if self.llm is None:
            return None
        tmpl = get_template(phase_id)
        prompt = tmpl.content + "\n\nENTREE_JSON:\n" + json.dumps(
            user_payload, ensure_ascii=False
        )
        if len(prompt)>12000:
            return None
        raw = self.llm(phase_id, prompt)
        parsed = parse_structured_json(raw, kind="object")
        if not parsed.ok:
            # Try array root for claim verify lists.
            parsed_a = parse_structured_json(raw, kind="array")
            if parsed_a.ok:
                return parsed_a.data
            return None
        return parsed.data

    def _phase_select(
        self,
        metric: PhaseMetric,
        *,
        question: str,
        passages: list[dict[str, Any]],
        allowed: set[str],
    ) -> list[dict[str, Any]]:
        payload = {"question": question, "passages": passages}
        model = self._call_llm("corpus.select", payload)
        out: list[dict[str, Any]] = []
        if isinstance(model, dict):
            rows = model.get("observations") or model.get("items") or []
        elif isinstance(model, list):
            rows = model
        else:
            rows = []
            # Host fallback: top passages as observations.
            for p in passages[:5]:
                out.append(
                    {
                        "criterion": question,
                        "proposition": (p.get("text") or "")[:240],
                        "passage_id": p.get("passage_id"),
                        "revision": p.get("revision"),
                        "kind": "observation",
                    }
                )
            metric.ok = True
            metric.stop_reason = "host_fallback_no_llm"
            metric.host_controlled = {"observations": out}
            metric.used_chars = sum(len(str(p.get("text") or "")) for p in passages[:5])
            return out

        for row in rows:
            if not isinstance(row, dict):
                continue
            rev = str(row.get("revision") or "")
            pid = str(row.get("passage_id") or row.get("id") or "")
            if not pid or not rev or not any(str(p.get("passage_id"))==pid and str(p.get("revision"))==rev for p in passages):
                metric.rejected_reason = "forged_revision" if rev not in allowed else "forged_passage"
                continue
            if pid not in {str(p.get("passage_id")) for p in passages}:
                metric.rejected_reason = "forged_passage"
                continue
            out.append(
                {
                    "criterion": row.get("criterion") or question,
                    "proposition": row.get("proposition") or row.get("text") or "",
                    "passage_id": pid,
                    "revision": rev,
                    "kind": row.get("kind") or "observation",
                }
            )
        metric.ok = True
        metric.model_payload = model
        metric.host_controlled = {"observations": out}
        metric.used_chars = sum(len(str(o.get("proposition") or "")) for o in out)
        return out

    def _phase_batch(
        self,
        metric: PhaseMetric,
        *,
        question: str,
        passages: list[dict[str, Any]],
        doc_statuses: list[dict[str, Any]],
        allowed_ids: set[str],
        allowed_revs: set[str],
    ) -> list[dict[str, Any]]:
        # Host document statuses always win for ledger fields.
        host_docs = []
        for st in doc_statuses:
            host_docs.append(
                {
                    "document_id": st.get("source_id"),
                    "revision": st.get("revision") or st.get("digest"),
                    "status": st.get("status"),
                    "note": st.get("note") or "",
                    "title": st.get("title") or "",
                }
            )
        model = self._call_llm(
            "corpus.batch",
            {"question": question, "documents": host_docs, "passages": passages},
        )
        rows: list[dict[str, Any]] = []
        if isinstance(model, dict):
            cand = model.get("documents") or model.get("items") or []
        elif isinstance(model, list):
            cand = model
        else:
            cand = []
            metric.stop_reason = "host_fallback_no_llm"
        status_by_id = {str(d["document_id"]): d for d in host_docs}
        for row in cand:
            if not isinstance(row, dict):
                continue
            did = str(row.get("document_id") or row.get("id") or "")
            rev = str(row.get("revision") or "")
            if did and did not in status_by_id and did not in allowed_ids:
                metric.rejected_reason = "forged_document"
                continue
            if rev and rev not in allowed_revs and did not in status_by_id:
                metric.rejected_reason = "forged_revision"
                continue
            host = status_by_id.get(did) or {}
            rows.append(
                {
                    "document_id": did or host.get("document_id"),
                    "revision": host.get("revision") or rev,
                    "status": host.get("status") or row.get("status") or "en attente/non traité",
                    "criteria": row.get("criteria") or [question],
                    "facts": row.get("facts") or [],
                    "note": host.get("note") or row.get("note") or "",
                }
            )
        if not rows:
            rows = [
                {
                    "document_id": d.get("document_id"),
                    "revision": d.get("revision"),
                    "status": d.get("status"),
                    "criteria": [question],
                    "facts": [],
                    "note": d.get("note") or "",
                }
                for d in host_docs
            ]
        metric.ok = True
        metric.host_controlled = {"documents": rows}
        metric.model_payload = model
        return rows

    def _phase_synthesize(
        self,
        metric: PhaseMetric,
        *,
        question: str,
        observations: list[dict[str, Any]],
        coverage: dict[str, Any],
        allowed_revs: set[str],
    ) -> dict[str, Any]:
        model = self._call_llm(
            "corpus.synthesize",
            {
                "question": question,
                "observations": observations,
                "coverage_ratio": coverage.get("coverage_ratio"),
                "gaps": coverage.get("gaps"),
            },
        )
        if isinstance(model, dict):
            # Strip forged coverage counters from model.
            synth = {
                "answer": model.get("answer") or model.get("synthesis") or "",
                "passage_ids": [
                    p
                    for p in (model.get("passage_ids") or [])
                    if str(p) in {str(o.get("passage_id")) for o in observations}
                ],
                "revisions": [
                    r for r in (model.get("revisions") or []) if str(r) in allowed_revs
                ],
                "limits": model.get("limits") or coverage.get("gaps") or [],
            }
            if model.get("coverage_ratio") is not None and model.get(
                "coverage_ratio"
            ) != coverage.get("coverage_ratio"):
                metric.rejected_reason = "forged_coverage_counter"
            metric.ok = True
            metric.model_payload = model
            metric.host_controlled = {"synthesis": synth}
            return synth
        # Host fallback
        answer = "; ".join(
            str(o.get("proposition") or "") for o in observations if o.get("proposition")
        )
        synth = {
            "answer": answer[:2000],
            "passage_ids": [o.get("passage_id") for o in observations],
            "revisions": [o.get("revision") for o in observations],
            "limits": coverage.get("gaps") or [],
        }
        metric.ok = True
        metric.stop_reason = "host_fallback_no_llm"
        metric.host_controlled = {"synthesis": synth}
        return synth

    def _phase_verify(
        self,
        metric: PhaseMetric,
        *,
        claims: list[dict[str, Any]],
        passages: list[dict[str, Any]],
        allowed_ids: set[str],
        allowed_revs: set[str],
        skipped: bool,
    ) -> list[dict[str, Any]]:
        verdicts: list[dict[str, Any]] = []
        if skipped and claims:
            for c in claims:
                cid = str(c.get("id") or uuid4())
                text = str(c.get("text") or "")
                supporting = [
                    p
                    for p in passages
                    if text and text.lower() in str(p.get("text") or "").lower()
                ]
                # Never borrow an unrelated passage to support a claim.
                verdicts.append(
                    {
                        "claim_id": cid,
                        "passage_ids": [p.get("passage_id") for p in supporting],
                        "revisions": [p.get("revision") for p in supporting],
                        "verdict": "supported" if supporting else "insufficient",
                        "reason": "host_exact_overlap" if supporting else "no_passage",
                    }
                )
            metric.ok = True
            metric.stop_reason = "host_exact_passage"
            metric.host_controlled = {"verdicts": verdicts}
            return verdicts

        model = self._call_llm(
            "verify.claims",
            {"claims": claims, "passages": passages},
        )
        rows = []
        if isinstance(model, dict):
            rows = model.get("verdicts") or model.get("claims") or []
        elif isinstance(model, list):
            rows = model
        for row in rows:
            if not isinstance(row, dict):
                continue
            pids = [str(x) for x in (row.get("passage_ids") or row.get("ids") or [])]
            revs = [str(x) for x in (row.get("revisions") or [])]
            if any(p and p not in allowed_ids for p in pids):
                metric.rejected_reason = "forged_passage"
                pids = [p for p in pids if p in allowed_ids]
            if any(r and r not in allowed_revs for r in revs):
                metric.rejected_reason = "forged_revision"
                revs = [r for r in revs if r in allowed_revs]
            verdict = str(row.get("verdict") or "insufficient").lower()
            # Normalize FR/EN brief labels.
            mapping = {
                "étayée": "supported",
                "etayee": "supported",
                "supported": "supported",
                "partiellement étayée": "partial",
                "partial": "partial",
                "contredite": "contradictory",
                "contradictory": "contradictory",
                "insuffisante": "insufficient",
                "insufficient": "insufficient",
            }
            verdict = mapping.get(verdict, verdict)
            pairs={str(p["passage_id"]):str(p["revision"]) for p in passages}
            if not pids or not revs or any(pairs.get(pid) not in revs for pid in pids):
                verdict="insufficient"
            if verdict not in {"supported", "partial", "contradictory", "insufficient"}:
                verdict = "insufficient"
            verdicts.append(
                {
                    "claim_id": str(row.get("claim_id") or row.get("id") or uuid4()),
                    "passage_ids": pids,
                    "revisions": revs,
                    "verdict": verdict,
                    "reason": str(row.get("reason") or "")[:500],
                }
            )
        if not verdicts and claims:
            # Host lexical check
            for c in claims:
                text = str(c.get("text") or "")
                hit = next(
                    (
                        p
                        for p in passages
                        if text and text.lower() in str(p.get("text") or "").lower()
                    ),
                    None,
                )
                verdicts.append(
                    {
                        "claim_id": str(c.get("id") or uuid4()),
                        "passage_ids": [hit.get("passage_id")] if hit else [],
                        "revisions": [hit.get("revision")] if hit else [],
                        "verdict": "supported" if hit else "insufficient",
                        "reason": "host_lexical" if hit else "no_overlap",
                    }
                )
            metric.stop_reason = metric.stop_reason or "host_fallback_no_llm"
        metric.ok = True
        metric.host_controlled = {"verdicts": verdicts}
        metric.model_payload = model
        return verdicts


def measure_vector_vs_lexical(
    *,
    docs: list[tuple[str, str]],
    paraphrase_queries: list[tuple[str, str]],
    embed_fn: Callable[[str], list[float]] | None = None,
) -> dict[str, Any]:
    """Compare lexical vs embedding recall on paraphrase pairs.

    Returns recommendation: wire vector only if paraphrase recall improves
    without collapsing precision.
    """
    from double_miroir.app.corpus.service import tokenize
    from double_miroir.app.embeddings.service import cosine, local_hash_embedding

    stub_embed = embed_fn is None
    embed = embed_fn or (lambda t: local_hash_embedding(t, dims=64))

    def lexical_hit(query: str, text: str) -> bool:
        q = set(tokenize(query))
        t = set(tokenize(text))
        if not q:
            return False
        return len(q & t) / len(q) >= 0.5

    lex_hits = 0
    vec_hits = 0
    vec_false = 0
    details = []
    doc_vecs = [(doc_id, text, embed(text)) for doc_id, text in docs]
    for query, expected_id in paraphrase_queries:
        lex_ok = any(
            lexical_hit(query, text) and doc_id == expected_id for doc_id, text in docs
        )
        qv = embed(query)
        ranked = sorted(
            ((doc_id, cosine(qv, vec)) for doc_id, _text, vec in doc_vecs),
            key=lambda x: x[1],
            reverse=True,
        )
        top_id = ranked[0][0] if ranked else None
        vec_ok = top_id == expected_id
        if lex_ok:
            lex_hits += 1
        if vec_ok:
            vec_hits += 1
        elif ranked and ranked[0][1] > 0.2:
            vec_false += 1
        details.append(
            {
                "query": query,
                "expected": expected_id,
                "lexical": lex_ok,
                "vector_top": top_id,
                "vector_ok": vec_ok,
                "vector_score": ranked[0][1] if ranked else 0.0,
            }
        )
    n = max(1, len(paraphrase_queries))
    lex_recall = lex_hits / n
    vec_recall = vec_hits / n
    gain = vec_recall - lex_recall
    # Hash stub is not semantic recall — never authorize product vector wiring on it.
    wire = (not stub_embed) and gain >= 0.15 and vec_false <= max(1, n // 4)
    if stub_embed:
        reason = (
            "Embeddings stub (local_hash) — pas de rappel sémantique produit ; "
            "conserver lexical. Qualification vectorielle live ouverte."
        )
    elif wire:
        reason = "Paraphrase gain significatif — câbler vectoriel."
    else:
        reason = "Pas de gain paraphrase significatif vs lexical — conserver lexical."
    return {
        "lexical_recall": lex_recall,
        "vector_recall": vec_recall,
        "gain": gain,
        "vector_false_positives": vec_false,
        "wire_vector": wire,
        "reason": reason,
        "embedding_model": "local_hash_64" if stub_embed else "custom",
        "live_qualification": "open" if stub_embed else ("passed" if wire else "open"),
        "details": details,
    }


def measure_semantic_recall_witness(
    *,
    docs: list[tuple[str, str]],
    cases: list[dict[str, Any]],
    forgotten_ids: set[str] | None = None,
    embed_fn: Callable[[str], list[float]] | None = None,
) -> dict[str, Any]:
    """Mixed witness for §11.3: paraphrases, homonyms, off-topic, forget, correction.

    Each case: ``{kind, query, expected_id?}`` where ``expected_id`` may be
    ``None`` (must miss) or a doc id. Forgotten ids are excluded from both
    lexical and vector candidates. Hash stub never authorizes wiring.
    """
    forgotten = set(forgotten_ids or ())
    active = [(doc_id, text) for doc_id, text in docs if doc_id not in forgotten]
    paraphrase = [
        (str(c["query"]), str(c["expected_id"]))
        for c in cases
        if c.get("kind") == "paraphrase" and c.get("expected_id")
    ]
    if paraphrase:
        base = measure_vector_vs_lexical(
            docs=active, paraphrase_queries=paraphrase, embed_fn=embed_fn
        )
    else:
        base = {
            "lexical_recall": 0.0,
            "vector_recall": 0.0,
            "gain": 0.0,
            "vector_false_positives": 0,
            "wire_vector": False,
            "reason": "Témoin mixte sans paraphrases — conserver lexical.",
            "embedding_model": "local_hash_64" if embed_fn is None else "custom",
            "live_qualification": "open",
            "details": [],
        }

    from double_miroir.app.corpus.service import tokenize
    from double_miroir.app.embeddings.service import cosine, local_hash_embedding

    stub_embed = embed_fn is None
    embed = embed_fn or (lambda t: local_hash_embedding(t, dims=64))

    def lexical_hit(query: str, text: str) -> bool:
        q = set(tokenize(query))
        t = set(tokenize(text))
        if not q:
            return False
        return len(q & t) / len(q) >= 0.5

    doc_vecs = [(doc_id, text, embed(text)) for doc_id, text in active]
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for case in cases:
        kind = str(case.get("kind") or "other")
        query = str(case.get("query") or "")
        expected = case.get("expected_id")
        lex_matches = [
            doc_id for doc_id, text in active if lexical_hit(query, text)
        ]
        qv = embed(query)
        ranked = sorted(
            ((doc_id, cosine(qv, vec)) for doc_id, _text, vec in doc_vecs),
            key=lambda x: x[1],
            reverse=True,
        )
        top_id = ranked[0][0] if ranked else None
        if expected is None:
            lex_ok = not lex_matches
            vec_ok = top_id is None or (ranked and ranked[0][1] <= 0.2)
        else:
            lex_ok = expected in lex_matches and str(expected) not in forgotten
            vec_ok = top_id == expected
        row = {
            "kind": kind,
            "query": query,
            "expected": expected,
            "lexical_ok": lex_ok,
            "vector_ok": vec_ok,
            "lexical_hits": lex_matches,
            "vector_top": top_id,
        }
        by_kind.setdefault(kind, []).append(row)

    kind_summary = {
        kind: {
            "n": len(rows),
            "lexical_pass": sum(1 for r in rows if r["lexical_ok"]),
            "vector_pass": sum(1 for r in rows if r["vector_ok"]),
        }
        for kind, rows in by_kind.items()
    }
    # Hash stub is never a semantic label; wire only from paraphrase gain.
    wire = bool(base.get("wire_vector")) and not stub_embed
    return {
        **base,
        "wire_vector": wire,
        "embedding_model": "local_hash_64" if stub_embed else base.get("embedding_model"),
        "semantic_label": False if stub_embed else True,
        "forgotten_excluded": sorted(forgotten),
        "kinds": kind_summary,
        "cases": [row for rows in by_kind.values() for row in rows],
        "reason": (
            base.get("reason")
            if paraphrase
            else "Témoin mixte sans paraphrases — conserver lexical."
        ),
    }
