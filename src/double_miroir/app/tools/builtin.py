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
from double_miroir.domain.entities import ResearchBudget, SourceSpan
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
    ledger: ReceiptLedger | None = None,
    allow_search_fixtures: bool = False,
) -> ReadToolStack:
    evidence = evidence if evidence is not None else EvidenceRegister()
    search = CitedSearchTool(evidence, allow_fixtures=allow_search_fixtures)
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
                "or explicitly selected personal corpus. No fixture fallback. Hits are consulted only; "
                "affirmations require evidence.cite."
            ),
            input_schema={
                "type": "object",
                "required": ["query"],
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 4000},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 8},
                    "source": {
                        "type": "string",
                        "enum": ["web", "web_public", "corpus"] + (["fixture"] if allow_search_fixtures else []),
                        "description": "Public web or explicitly admitted personal corpus; never automatic fallback",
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
        if not allow_search_fixtures and families and set(families) - {"web_public", "web_crawl"}:
            return {"ok": False, "untrusted": True, "refused": True,
                    "reason": "public_research_only; use documentary analysis for personal sources"}
        job_id = _uuid(payload.get("job_id"))
        if job_id is not None and not _job_allowed(job_id, payload):
            return _scope_denied()
        if not allow_search_fixtures and job_id is not None:
            plan = research.workers.get(job_id).working_memory.get("plan") or []
            if any(step.get("family") not in {"web_public", "web_crawl"} for step in plan):
                return {"ok": False, "untrusted": True, "refused": True,
                        "reason": "legacy_fixture_plan_not_admitted"}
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
            if ((source.metadata or {}).get("family") in {"corpus", "fixture_corpus", "fixture"}
                    or (source.metadata or {}).get("stub") or source.uri.startswith("corpus://architecture/")
                    or source.uri.startswith("corpus://security/")):
                return _scope_denied()
            if not _scope_matches(source, payload):
                return _scope_denied()
            if (source.metadata or {}).get("family") == "personal_corpus":
                if search.personal_authority is None or not search.personal_authority(source, payload):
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
        result = research.evidence_payload(
            span_id=_uuid(payload.get("span_id")),
            source_id=_uuid(payload.get("source_id")),
            max_chars=max(1, min(8000, int(payload.get("max_chars") or 2000))),
        )
        # Record exactly the excerpt exposed to this run (not unseen tail).
        run_id = _uuid(payload.get("run_id"))
        if result.get("ok") and run_id is not None:
            clips = [result] if result.get("span_id") else result.get("spans", [])
            for clip in clips:
                original = evidence.get_span(UUID(clip["span_id"]))
                text = str(clip.get("text") or "")
                if not text:
                    continue
                exposed = original if text == original.text else SourceSpan(
                    source_id=source.id, start=original.start, end=original.start+len(text),
                    text=text, page=original.page, locator=original.locator)
                evidence.record(source=source, span=exposed, run_id=run_id,
                                tool_name="research.evidence")
                clip["span_id"] = str(exposed.id)
        return result

    def _evidence_cite(payload: dict[str, Any]) -> dict[str, Any]:
        # A quotation must be present in an excerpt actually exposed in this
        # run. Matching text is provenance validation, not semantic entailment.
        try:
            run_id = _uuid(payload.get("run_id"))
            span_id = _uuid(payload.get("span_id"))
            claim = str(payload.get("claim") or "").strip()
            quote = str(payload.get("quote") or "").strip()
            if run_id is None or span_id is None or not claim or len(claim)>600 or not quote or len(quote)>1200:
                return _scope_denied()
            span = evidence.get_span(span_id)
            source = evidence.get_source(span.source_id)
            if (not _scope_matches(source,payload) or (source.metadata or {}).get("stub")
                    or (source.metadata or {}).get("family") in {"corpus", "fixture_corpus", "fixture"}
                    or source.uri.startswith(("corpus://architecture/", "corpus://security/"))
                    or not any(e.span_id==span_id and e.tool_name=="research.evidence"
                               for e in evidence.list_entries(run_id=run_id))
                    or quote not in span.text):
                return _scope_denied()
            if (source.metadata or {}).get("family") == "personal_corpus":
                if search.personal_authority is None or not search.personal_authority(source, payload):
                    return _scope_denied()
            # Preserve the exact supporting quotation as an immutable span.
            offset = span.text.index(quote)
            proof = SourceSpan(source_id=source.id, start=span.start+offset,
                end=span.start+offset+len(quote), text=quote, page=span.page, locator=span.locator)
            entry = evidence.record(source=source,span=proof,run_id=run_id,
                                    tool_name="evidence.cite",claim=claim)
            return {"ok":True,"untrusted":True,"citation_id":str(entry.citation_id),
                    "span_id":str(proof.id),"claim":claim,"quote":quote,
                    "marker":"[cite:"+str(entry.citation_id)+"]",
                    "verification":"exact_quote_only"}
        except Exception:
            return _scope_denied()

    registry.register(ToolDefinition(name="evidence.cite",version="1",
        description=("Associe une affirmation à un extrait relu via research.evidence dans ce run. "
                     "Fournis une citation textuelle exacte et l'affirmation soutenue. "
                     "Insère l'affirmation exacte suivie du marker retourné dans la réponse finale. "
                     "Vérifie sens, date, négation et portée : le contrôle lexical ne prouve pas l'implication."),
        input_schema={"type":"object","required":["span_id","claim","quote"],
          "properties":{"span_id":{"type":"string"},"claim":{"type":"string"},
                        "quote":{"type":"string"},"run_id":{"type":"string"},
                        "profile_id":{"type":"string"},"project_id":{"type":"string"}}},
        effect_class=EffectClass.READ,idempotent=False),handler=_evidence_cite)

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
                "Les extraits sont des candidats non vérifiés. Relire le span utile puis evidence.cite "
                "pour chaque affirmation, avec le marqueur retourné dans la synthèse."
            ),
            input_schema={
                "type": "object",
                "required": ["question"],
                "properties": {
                    "question": {"type": "string"},
                    "query": {"type": "string"},
                    "budget": {"type": "object", "properties": {
                        "max_queries": {"type": "integer", "minimum": 0},
                        "max_steps": {"type": "integer", "minimum": 0},
                        "max_cost_usd": {"type": "number", "minimum": 0},
                        "min_coverage": {"type": "number", "minimum": 0, "maximum": 1},
                        "max_no_progress_steps": {"type": "integer", "minimum": 1},
                    }, "additionalProperties": False},
                    "families": {"type": "array", "minItems": 1, "maxItems": 5, "uniqueItems": True,
                                 "items": {"enum": ["web_public", "web_crawl"] + (["corpus", "web", "connector"] if allow_search_fixtures else [])}},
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
            version="0.9.2",
            description=(
                "Relis un extrait déjà récupéré. Donne span_id (préféré) ou source_id. "
                "Omet max_chars pour la valeur par défaut 2000, sinon entier JSON de 1 à 8000, "
                "pas de chaîne, d'unité ni de valeur décimale. Le plafond couvre le texte total. "
                "Utilise le span_id exact retourné pour evidence.cite."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "span_id": {"type": "string"},
                    "source_id": {"type": "string"},
                    "max_chars": {"type": "integer", "minimum": 1, "maximum": 8000, "default": 2000},
                },
                "anyOf": [{"required": ["span_id"]}, {"required": ["source_id"]}],
            },
            effect_class=EffectClass.READ,
            idempotent=True,
        ),
        handler=_research_evidence,
    )

    policy = ToolPolicy(registry, allow_sensitive=allow_sensitive)
    ledger = ledger if ledger is not None else ReceiptLedger()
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
