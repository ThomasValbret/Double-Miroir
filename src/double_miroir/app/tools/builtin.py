"""Register read + research tools into the existing registry + policy stack."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from double_miroir.app.artifacts.manager import ArtifactManager
from double_miroir.app.research.deep_search import DeepResearchService
from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.app.tools.files import FileReadTool
from double_miroir.app.tools.invoke import ToolInvoker
from double_miroir.app.tools.policy import ToolPolicy
from double_miroir.app.tools.receipts import ReceiptLedger
from double_miroir.app.tools.registry import ToolDefinition, ToolRegistry
from double_miroir.app.tools.search import CitedSearchTool
from double_miroir.domain.entities import ResearchBudget
from double_miroir.domain.receipts import EffectClass
from double_miroir.workers.base import DurableWorkerStore


@dataclass
class ReadToolStack:
    """Bundled read-tool wiring for demos and the conversation layer."""

    registry: ToolRegistry
    policy: ToolPolicy
    ledger: ReceiptLedger
    invoker: ToolInvoker
    evidence: EvidenceRegister
    search: CitedSearchTool
    files: FileReadTool
    artifacts: ArtifactManager
    research: DeepResearchService


def build_read_tool_stack(
    *, allow_sensitive: bool = False, evidence: EvidenceRegister | None = None,
    workers: DurableWorkerStore | None = None,
) -> ReadToolStack:
    evidence = evidence if evidence is not None else EvidenceRegister()
    search = CitedSearchTool(evidence)
    files = FileReadTool(evidence)
    artifacts = ArtifactManager()
    workers = workers if workers is not None else DurableWorkerStore()
    research = DeepResearchService(evidence=evidence, workers=workers)

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="search.cited",
            version="0.5.0",
            description=(
                "Cited search via limited public web (DuckDuckGo/Wikipedia), "
                "corpus fallback when the engine is down. Hits are consulted only; "
                "affirmations require evidence.cite."
            ),
            input_schema={
                "type": "object",
                "required": ["query"],
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1},
                    "source": {
                        "type": "string",
                        "description": "web_public | corpus (optional force)",
                    },
                    "run_id": {"type": "string"},
                    "profile_id": {"type": "string"},
                    "project_id": {"type": "string"},
                },
            },
            output_schema={
                "type": "object",
                "properties": {
                    "untrusted": {"type": "boolean"},
                    "hits": {"type": "array"},
                },
            },
            effect_class=EffectClass.READ,
            idempotent=True,
            estimated_cost_usd=0.0,
        ),
        handler=search.as_handler(),
    )
    registry.register(
        ToolDefinition(
            name="files.detect",
            version="0.3.0",
            description="Detect file format from name/content (OCR advanced = stub).",
            input_schema={
                "type": "object",
                "required": ["filename"],
                "properties": {"filename": {"type": "string"}},
            },
            effect_class=EffectClass.READ,
            idempotent=True,
        ),
        handler=files.as_detect_handler(),
    )
    registry.register(
        ToolDefinition(
            name="files.read",
            version="0.3.0",
            description="Read/parse a file into an untrusted SourceSpan.",
            input_schema={
                "type": "object",
                "properties": {
                    "filename": {"type": "string"},
                    "attachment_id": {"type": "string"},
                    "max_chars": {"type": "integer"},
                    "run_id": {"type": "string"},
                    "profile_id": {"type": "string"},
                    "project_id": {"type": "string"},
                },
            },
            effect_class=EffectClass.READ,
            idempotent=True,
        ),
        handler=files.as_read_handler(),
    )

    def _uuid(raw: Any) -> UUID | None:
        return UUID(str(raw)) if raw else None

    def _scope_matches(resource: Any, payload: dict[str, Any]) -> bool:
        return (resource.profile_id == _uuid(payload.get("profile_id"))
                and resource.project_id == _uuid(payload.get("project_id")))

    def _job_allowed(job_id: UUID, payload: dict[str, Any]) -> bool:
        try:
            return _scope_matches(research.workers.get(job_id), payload)
        except Exception:
            return False

    def _scope_denied() -> dict[str, Any]:
        return {"ok": False, "untrusted": True, "refused": True,
                "error": "resource_not_found_or_not_authorized"}

    def _research_deep(payload: dict[str, Any]) -> dict[str, Any]:
        question = str(payload.get("question") or payload.get("query") or "")
        if not question.strip():
            return {"ok": False, "untrusted": True, "error": "question required"}
        budget_raw = payload.get("budget") or {}
        defaults = research.default_budget
        budget = ResearchBudget(
            max_queries=max(0, min(defaults.max_queries, int(budget_raw.get("max_queries", 8)))),
            max_steps=max(0, min(defaults.max_steps, int(budget_raw.get("max_steps", 12)))),
            max_cost_usd=max(0.0, min(defaults.max_cost_usd, float(budget_raw.get("max_cost_usd", 0.5)))),
            min_coverage=max(0.5, min(1.0, float(budget_raw.get("min_coverage", 0.6)))),
            max_no_progress_steps=max(1, min(defaults.max_no_progress_steps, int(budget_raw.get("max_no_progress_steps", 3)))),
        )
        families = payload.get("families")
        job_id = _uuid(payload.get("job_id"))
        if job_id is not None and not _job_allowed(job_id, payload):
            return _scope_denied()
        result = research.run(
            question,
            run_id=_uuid(payload.get("run_id")),
            profile_id=_uuid(payload.get("profile_id")),
            project_id=_uuid(payload.get("project_id")),
            budget=budget,
            families=list(families) if isinstance(families, list) else None,
            job_id=_uuid(payload.get("job_id")),
        )
        return result.as_dict(compact=True)

    def _research_status(payload: dict[str, Any]) -> dict[str, Any]:
        job_id = _uuid(payload.get("job_id"))
        if job_id is None:
            return {"ok": False, "untrusted": True, "error": "job_id required"}
        compact = payload.get("compact", True) is not False
        if not _job_allowed(job_id, payload):
            return _scope_denied()
        return research.status(job_id, compact=bool(compact))

    def _research_evidence(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            sid = _uuid(payload.get("source_id"))
            span_id = _uuid(payload.get("span_id"))
            if span_id is not None:
                actual = research.evidence.get_span(span_id).source_id
                if sid is not None and sid != actual:
                    return _scope_denied()
                sid = actual
            if sid is None:
                return _scope_denied()
            source = research.evidence.get_source(sid)
            if not _scope_matches(source, payload):
                return _scope_denied()
            # This route serves research results, not attachment bytes or
            # revoked project documents. Those have their own ACL-aware reader.
            if (source.metadata or {}).get("attachment_id") or not any(
                entry.source_id == sid and entry.tool_name in {"research.deep", "search.cited"}
                for entry in research.evidence.list_entries()
            ):
                return _scope_denied()
        except Exception:
            return _scope_denied()
        return research.evidence_payload(
            span_id=_uuid(payload.get("span_id")),
            source_id=_uuid(payload.get("source_id")),
            max_chars=max(1, min(8000, int(payload.get("max_chars") or 2000))),
        )

    def _research_cancel(payload: dict[str, Any]) -> dict[str, Any]:
        job_id = _uuid(payload.get("job_id"))
        if job_id is None:
            return {"ok": False, "untrusted": True, "error": "job_id required"}
        if not _job_allowed(job_id, payload):
            return _scope_denied()
        return research.cancel(job_id)

    registry.register(
        ToolDefinition(
            name="research.deep",
            version="0.9.2",
            description=(
                "Deep research compact: crawl/search hors prompt, pertinence auto, "
                "retour = coverage + fact_ledger (clips) + for_llm (résidu) + outcome. "
                "Pour le texte d’un span : research.evidence. "
                "Citations = evidence.cite seulement."
            ),
            input_schema={
                "type": "object",
                "required": ["question"],
                "properties": {
                    "question": {"type": "string"},
                    "query": {"type": "string"},
                    "budget": {"type": "object"},
                    "families": {"type": "array", "items": {"type": "string"}},
                    "job_id": {"type": "string"},
                    "run_id": {"type": "string"},
                    "profile_id": {"type": "string"},
                    "project_id": {"type": "string"},
                },
            },
            effect_class=EffectClass.READ,
            idempotent=False,
            estimated_cost_usd=0.0,
        ),
        handler=_research_deep,
    )
    registry.register(
        ToolDefinition(
            name="research.cancel",
            version="0.9.2",
            description="Cancel a deep-research job; trails stay checkpointed.",
            input_schema={
                "type": "object",
                "required": ["job_id"],
                "properties": {"job_id": {"type": "string"}},
            },
            effect_class=EffectClass.READ,
            idempotent=True,
        ),
        handler=_research_cancel,
    )
    registry.register(
        ToolDefinition(
            name="research.status",
            version="0.9.1",
            description="Statut job deep-research (compact par défaut).",
            input_schema={
                "type": "object",
                "required": ["job_id"],
                "properties": {
                    "job_id": {"type": "string"},
                    "compact": {"type": "boolean"},
                },
            },
            effect_class=EffectClass.READ,
            idempotent=True,
        ),
        handler=_research_status,
    )
    registry.register(
        ToolDefinition(
            name="research.evidence",
            version="0.9.1",
            description=(
                "Fetch on-demand d’un span/source déjà récupéré (texte utile sans "
                "renvoyer tout le crawl dans le contexte)."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "span_id": {"type": "string"},
                    "source_id": {"type": "string"},
                    "max_chars": {"type": "integer"},
                },
            },
            effect_class=EffectClass.READ,
            idempotent=True,
        ),
        handler=_research_evidence,
    )

    policy = ToolPolicy(registry, allow_sensitive=allow_sensitive)
    ledger = ReceiptLedger()
    invoker = ToolInvoker(registry, policy, ledger)
    return ReadToolStack(
        registry=registry,
        policy=policy,
        ledger=ledger,
        invoker=invoker,
        evidence=evidence,
        search=search,
        files=files,
        artifacts=artifacts,
        research=research,
    )
