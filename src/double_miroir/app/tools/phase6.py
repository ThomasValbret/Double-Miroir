"""Register phase-6 deep research + multimodal tools on registry/policy/receipts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from double_miroir.app.multimodal.service import MultimodalService
from double_miroir.app.research.deep_search import DeepResearchService
from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.app.tools.invoke import ToolInvoker
from double_miroir.app.tools.policy import ToolPolicy
from double_miroir.app.tools.receipts import ReceiptLedger
from double_miroir.app.tools.registry import ToolDefinition, ToolRegistry
from double_miroir.domain.entities import ResearchBudget
from double_miroir.domain.receipts import EffectClass
from double_miroir.workers.base import DurableWorkerStore
from double_miroir.workers.multimodal_worker import MultimodalWorker
from double_miroir.workers.research_worker import ResearchWorker


@dataclass
class Phase6ToolStack:
    registry: ToolRegistry
    policy: ToolPolicy
    ledger: ReceiptLedger
    invoker: ToolInvoker
    evidence: EvidenceRegister
    research: DeepResearchService
    research_worker: ResearchWorker
    multimodal: MultimodalService
    multimodal_worker: MultimodalWorker
    workers: DurableWorkerStore
    context: object


def build_phase6_tool_stack(
    *,
    allow_sensitive: bool = False,
    registry: ToolRegistry | None = None,
    ledger: ReceiptLedger | None = None,
    evidence: EvidenceRegister | None = None,
) -> Phase6ToolStack:
    evidence = evidence or EvidenceRegister()
    workers = DurableWorkerStore()
    research = DeepResearchService(evidence=evidence, workers=workers)
    research_worker = ResearchWorker(research, workers=workers)
    multimodal = MultimodalService()
    multimodal_worker = MultimodalWorker(multimodal, workers=workers)
    from double_miroir.app.context.builder import ContextBuilder

    context = ContextBuilder(evidence=evidence)

    registry = registry or ToolRegistry()
    ledger = ledger or ReceiptLedger()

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
        budget = ResearchBudget(
            max_queries=int(budget_raw.get("max_queries", 12)),
            max_steps=int(budget_raw.get("max_steps", 16)),
            max_cost_usd=float(budget_raw.get("max_cost_usd", 0.5)),
            min_coverage=float(budget_raw.get("min_coverage", 0.8)),
            max_no_progress_steps=int(budget_raw.get("max_no_progress_steps", 3)),
        )
        families = payload.get("families")
        job_id = _uuid(payload.get("job_id"))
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
            job_id=job_id,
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
            max_chars=int(payload.get("max_chars") or 2000),
        )

    def _research_cancel(payload: dict[str, Any]) -> dict[str, Any]:
        job_id = _uuid(payload.get("job_id"))
        if job_id is None:
            return {"ok": False, "untrusted": True, "error": "job_id required"}
        if not _job_allowed(job_id, payload):
            return _scope_denied()
        return research.cancel(job_id)

    def _image_generate(payload: dict[str, Any]) -> dict[str, Any]:
        actor = _uuid(payload.get("profile_id"))
        if actor is None:
            return {"ok": False, "untrusted": True, "error": "profile_id required"}
        return multimodal_worker.run_image_generate(
            str(payload.get("prompt", "")),
            actor=actor,
            project_id=_uuid(payload.get("project_id")),
            run_id=_uuid(payload.get("run_id")),
        )

    def _image_edit(payload: dict[str, Any]) -> dict[str, Any]:
        actor = _uuid(payload.get("profile_id"))
        if actor is None:
            return {"ok": False, "untrusted": True, "error": "profile_id required"}
        return multimodal.edit_image(
            actor=actor,
            source_ref=payload.get("source_ref"),
            media_id=_uuid(payload.get("media_id")),
            instruction=str(payload.get("instruction", "")),
            project_id=_uuid(payload.get("project_id")),
            run_id=_uuid(payload.get("run_id")),
        )

    def _audio_transcribe(payload: dict[str, Any]) -> dict[str, Any]:
        actor = _uuid(payload.get("profile_id"))
        audio_ref = str(payload.get("audio_ref", ""))
        if not audio_ref:
            return {"ok": False, "untrusted": True, "error": "audio_ref required"}
        if actor is None:
            return multimodal.transcribe(audio_ref=audio_ref)
        return multimodal_worker.run_transcribe(
            audio_ref, actor=actor, run_id=_uuid(payload.get("run_id"))
        )

    def _audio_tts(payload: dict[str, Any]) -> dict[str, Any]:
        actor = _uuid(payload.get("profile_id"))
        if actor is None:
            return {"ok": False, "untrusted": True, "error": "profile_id required"}
        return multimodal.synthesize(
            str(payload.get("text", "")),
            actor=actor,
            project_id=_uuid(payload.get("project_id")),
            run_id=_uuid(payload.get("run_id")),
            voice=str(payload.get("voice", "neutral")),
        )

    def _voice_open(payload: dict[str, Any]) -> dict[str, Any]:
        actor = _uuid(payload.get("profile_id"))
        if actor is None:
            return {"ok": False, "untrusted": True, "error": "profile_id required"}
        session = multimodal.voice.open(
            profile_id=actor,
            project_id=_uuid(payload.get("project_id")),
            run_id=_uuid(payload.get("run_id")),
            barge_in_enabled=bool(payload.get("barge_in_enabled", True)),
        )
        return {
            "ok": True,
            "untrusted": True,
            "stub": True,
            "tool": "voice.open",
            "session": session.model_dump(mode="json"),
        }

    def _voice_listen(payload: dict[str, Any]) -> dict[str, Any]:
        sid = _uuid(payload.get("session_id"))
        if sid is None:
            return {"ok": False, "untrusted": True, "error": "session_id required"}
        return multimodal.voice.listen(sid, audio_ref=str(payload.get("audio_ref", "")))

    def _voice_speak(payload: dict[str, Any]) -> dict[str, Any]:
        sid = _uuid(payload.get("session_id"))
        if sid is None:
            return {"ok": False, "untrusted": True, "error": "session_id required"}
        return multimodal.voice.speak(sid, text=str(payload.get("text", "")))

    def _voice_interrupt(payload: dict[str, Any]) -> dict[str, Any]:
        sid = _uuid(payload.get("session_id"))
        if sid is None:
            return {"ok": False, "untrusted": True, "error": "session_id required"}
        return multimodal.voice.interrupt(
            sid, reason=str(payload.get("reason", "barge_in"))
        )

    registry.register(
        ToolDefinition(
            name="research.deep",
            version="0.6.1",
            description=(
                "Deep research compact: pertinence auto, fact_ledger + for_llm. "
                "Détail span via research.evidence."
            ),
            input_schema={
                "type": "object",
                "required": ["question"],
                "properties": {
                    "question": {"type": "string"},
                    "query": {"type": "string"},
                    "job_id": {"type": "string"},
                    "run_id": {"type": "string"},
                    "profile_id": {"type": "string"},
                    "project_id": {"type": "string"},
                    "families": {"type": "array", "items": {"type": "string"}},
                    "budget": {"type": "object"},
                },
            },
            effect_class=EffectClass.READ,
            idempotent=False,
            estimated_cost_usd=0.05,
            timeout_seconds=120,
        ),
        handler=_research_deep,
    )
    registry.register(
        ToolDefinition(
            name="research.status",
            version="0.6.1",
            description="Inspect deep-research job status (compact by default).",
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
            version="0.6.1",
            description="Fetch on-demand d’un span/source déjà récupéré.",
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
    registry.register(
        ToolDefinition(
            name="research.cancel",
            version="0.6.2",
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
            name="image.generate",
            version="0.6.0",
            description="Generate an image (stub provider) as an untrusted media artefact.",
            input_schema={
                "type": "object",
                "required": ["prompt", "profile_id"],
                "properties": {
                    "prompt": {"type": "string"},
                    "profile_id": {"type": "string"},
                    "project_id": {"type": "string"},
                    "run_id": {"type": "string"},
                },
            },
            effect_class=EffectClass.WRITE_REVERSIBLE,
            idempotent=False,
            estimated_cost_usd=0.02,
        ),
        handler=_image_generate,
    )
    registry.register(
        ToolDefinition(
            name="image.edit",
            version="0.6.0",
            description="Edit an image (stub provider) from source_ref or media_id.",
            input_schema={
                "type": "object",
                "required": ["instruction", "profile_id"],
                "properties": {
                    "instruction": {"type": "string"},
                    "source_ref": {"type": "string"},
                    "media_id": {"type": "string"},
                    "profile_id": {"type": "string"},
                },
            },
            effect_class=EffectClass.WRITE_REVERSIBLE,
            idempotent=False,
        ),
        handler=_image_edit,
    )
    registry.register(
        ToolDefinition(
            name="audio.transcribe",
            version="0.6.0",
            description="Transcribe audio (preview or live ASR); transcript is untrusted.",
            input_schema={
                "type": "object",
                "required": ["audio_ref"],
                "properties": {
                    "audio_ref": {"type": "string"},
                    "profile_id": {"type": "string"},
                    "language": {"type": "string"},
                },
            },
            effect_class=EffectClass.READ,
            idempotent=True,
        ),
        handler=_audio_transcribe,
    )
    registry.register(
        ToolDefinition(
            name="audio.tts",
            version="0.6.0",
            description="Synthesize speech (stub TTS) into an audio media artefact.",
            input_schema={
                "type": "object",
                "required": ["text", "profile_id"],
                "properties": {
                    "text": {"type": "string"},
                    "profile_id": {"type": "string"},
                    "voice": {"type": "string"},
                },
            },
            effect_class=EffectClass.WRITE_REVERSIBLE,
            idempotent=False,
        ),
        handler=_audio_tts,
    )
    registry.register(
        ToolDefinition(
            name="voice.open",
            version="0.6.0",
            description="Open an interruptible voice session (stub backends).",
            input_schema={
                "type": "object",
                "required": ["profile_id"],
                "properties": {
                    "profile_id": {"type": "string"},
                    "barge_in_enabled": {"type": "boolean"},
                },
            },
            effect_class=EffectClass.WRITE_REVERSIBLE,
            idempotent=False,
        ),
        handler=_voice_open,
    )
    registry.register(
        ToolDefinition(
            name="voice.listen",
            version="0.6.0",
            description="Listen + transcribe a user audio turn in a voice session.",
            input_schema={
                "type": "object",
                "required": ["session_id", "audio_ref"],
                "properties": {
                    "session_id": {"type": "string"},
                    "audio_ref": {"type": "string"},
                },
            },
            effect_class=EffectClass.READ,
            idempotent=False,
        ),
        handler=_voice_listen,
    )
    registry.register(
        ToolDefinition(
            name="voice.speak",
            version="0.6.0",
            description="Speak a turn via stub TTS in a voice session.",
            input_schema={
                "type": "object",
                "required": ["session_id", "text"],
                "properties": {
                    "session_id": {"type": "string"},
                    "text": {"type": "string"},
                },
            },
            effect_class=EffectClass.WRITE_REVERSIBLE,
            idempotent=False,
        ),
        handler=_voice_speak,
    )
    registry.register(
        ToolDefinition(
            name="voice.interrupt",
            version="0.6.0",
            description="Barge-in interrupt while the assistant is speaking.",
            input_schema={
                "type": "object",
                "required": ["session_id"],
                "properties": {
                    "session_id": {"type": "string"},
                    "reason": {"type": "string"},
                },
            },
            effect_class=EffectClass.WRITE_REVERSIBLE,
            idempotent=True,
        ),
        handler=_voice_interrupt,
    )

    policy = ToolPolicy(registry, allow_sensitive=allow_sensitive)
    invoker = ToolInvoker(registry, policy, ledger)
    return Phase6ToolStack(
        registry=registry,
        policy=policy,
        ledger=ledger,
        invoker=invoker,
        evidence=evidence,
        research=research,
        research_worker=research_worker,
        multimodal=multimodal,
        multimodal_worker=multimodal_worker,
        workers=workers,
        context=context,
    )
