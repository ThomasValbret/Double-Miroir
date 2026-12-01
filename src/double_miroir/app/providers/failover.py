"""Provider failover via portable checkpoint — explicit degradation only."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from double_miroir.adapters.providers.base import CompatibilityPack
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.app.providers.router import ProviderRouter, RoutingDecision
from double_miroir.app.run.orchestrator import RunOrchestrator
from double_miroir.domain.entities import (
    DegradationNotice,
    PortableCheckpointPayload,
    RoutingPreference,
    Run,
)
from double_miroir.domain.errors import DomainError, PolicyDeniedError
from double_miroir.domain.states import RunState


@dataclass
class FailoverResult:
    source_run: Run
    new_run: Run
    target: RoutingDecision
    portable: PortableCheckpointPayload
    degradation: DegradationNotice | None = None
    checkpoint_id: str = ""
    journal_note: str = ""


def build_portable_checkpoint(
    run: Run,
    *,
    working_memory: dict[str, Any] | None = None,
    validated_decisions: list[str] | None = None,
    artifact_ids: list[UUID] | None = None,
    evidence_refs: list[str] | None = None,
    required_tools: list[str] | None = None,
    required_capabilities: list[str] | None = None,
) -> PortableCheckpointPayload:
    """Extract portable state — never includes hidden model/provider session state."""
    wm = dict(working_memory or {})
    # Strip any accidental model-session keys.
    for key in list(wm):
        if key.startswith("model_") or key in {"provider_session", "kv_cache", "hidden_state"}:
            del wm[key]
    return PortableCheckpointPayload(
        goal=run.goal,
        state=run.state,
        budget=run.budget.model_copy(deep=True),
        validated_decisions=list(validated_decisions or wm.get("validated_decisions", [])),
        artifact_ids=list(artifact_ids or []),
        evidence_refs=list(evidence_refs or []),
        required_tools=list(required_tools or wm.get("required_tools", [])),
        required_capabilities=list(
            required_capabilities or wm.get("required_capabilities", [])
        ),
        working_memory=wm,
        source_provider=run.provider,
        source_model=run.model,
    )


def assess_degradation(
    pack: CompatibilityPack,
    portable: PortableCheckpointPayload,
) -> DegradationNotice | None:
    missing_tools = [t for t in portable.required_tools if t not in pack.supported_tools]
    missing_caps: list[str] = []
    caps = pack.capabilities
    for name in portable.required_capabilities:
        ok = {
            "tools": caps.tools,
            "structured_json": caps.structured_json,
            "vision": caps.vision,
            "audio": caps.audio,
            "streaming": caps.streaming,
            "cited_search": caps.cited_search,
            "code_exec": caps.code_exec,
        }.get(name, False)
        if not ok:
            missing_caps.append(name)
    if not missing_tools and not missing_caps:
        return None
    parts: list[str] = []
    if missing_tools:
        parts.append(f"missing tools: {', '.join(missing_tools)}")
    if missing_caps:
        parts.append(f"missing capabilities: {', '.join(missing_caps)}")
    return DegradationNotice(
        missing_tools=missing_tools,
        missing_capabilities=missing_caps,
        message="; ".join(parts),
        accepted=False,
    )


class ProviderFailover:
    """Failover creates a *new* run from a portable checkpoint (policy-gated)."""

    def __init__(
        self,
        orchestrator: RunOrchestrator | None = None,
        gateway: ProviderGateway | None = None,
        router: ProviderRouter | None = None,
    ) -> None:
        self.orchestrator = orchestrator or RunOrchestrator()
        self.gateway = gateway or ProviderGateway()
        self.router = router or ProviderRouter(self.gateway)

    def failover(
        self,
        run_id: UUID,
        *,
        reason: str,
        prefs: RoutingPreference | None = None,
        accept_degradation: bool = False,
        target_provider: str | None = None,
    ) -> FailoverResult:
        run = self.orchestrator.get(run_id)
        if run.state in {RunState.COMPLETE, RunState.CANCELLED}:
            raise DomainError(f"Cannot failover terminal run in state {run.state}")

        portable = build_portable_checkpoint(
            run,
            working_memory=self.orchestrator.working_memory(run_id),
        )
        # Persist portable snapshot on the source run checkpoint.
        wm = dict(self.orchestrator.working_memory(run_id))
        wm["portable"] = portable.model_dump(mode="json")
        cp = self.orchestrator.save_checkpoint(run_id, working_memory=wm)
        run = self.orchestrator.get(run_id)

        prefs = prefs or RoutingPreference(
            require_tools=list(portable.required_tools),
            require_capabilities=list(portable.required_capabilities),
            exclude_providers=[run.provider] if run.provider else [],
        )
        if run.provider and run.provider not in prefs.exclude_providers:
            prefs.exclude_providers = [*prefs.exclude_providers, run.provider]

        if target_provider:
            decision = self.router.require_named(target_provider)
        else:
            try:
                decision = self.router.route(prefs)
            except PolicyDeniedError:
                # Retry without hard tool requirements so we can surface degradation.
                soft = prefs.model_copy(
                    update={"require_tools": [], "require_capabilities": []}
                )
                decision = self.router.route(soft)

        degradation = assess_degradation(decision.pack, portable)
        if degradation and not accept_degradation:
            raise PolicyDeniedError(
                "Failover would drop required capabilities without explicit acceptance: "
                + degradation.message
            )
        if degradation and accept_degradation:
            degradation = degradation.model_copy(update={"accepted": True})

        # Mark source run failed (provider outage) — do not reuse its lock.
        self.orchestrator.advance(run_id, RunState.FAILED, reason=f"failover:{reason}")
        source = self.orchestrator.get(run_id)

        new_run = self.orchestrator.create_run(
            conversation_id=run.conversation_id,
            profile_id=run.profile_id,
            project_id=run.project_id,
            goal=portable.goal,
            budget=portable.budget.model_copy(deep=True),
        )
        # Resume portable state onto the new run (state + working memory).
        wm = dict(portable.working_memory)
        if degradation:
            wm["degradation"] = degradation.model_dump(mode="json")
        wm["failover_from"] = str(run.id)
        wm["failover_reason"] = reason
        self.orchestrator.working_memory(new_run.id).update(wm)

        # Jump new run to the portable state via allowed path when possible;
        # otherwise stay at INTAKE with portable payload attached.
        if portable.state not in {RunState.INTAKE, RunState.COMPLETE}:
            # Store desired resume state; orchestrator still owns transitions.
            self.orchestrator.working_memory(new_run.id)["resume_state"] = portable.state.value

        new_run = new_run.model_copy(
            update={
                "provider": decision.provider,
                "model": decision.model,
                "checkpoint_id": cp.id,
            }
        )
        self.gateway.bind_run(new_run.id, decision.provider)
        new_run = self.orchestrator.update_run(new_run)

        note = (
            f"failover {run.provider} -> {decision.provider} "
            f"degradation={'yes' if degradation else 'none'}"
        )
        self.orchestrator.journal.append(
            new_run.id,
            "provider.failover",
            state=new_run.state,
            payload={
                "from_run": str(run.id),
                "from_provider": run.provider,
                "to_provider": decision.provider,
                "reason": reason,
                "degradation": degradation.model_dump(mode="json") if degradation else None,
                "portable_checkpoint_id": cp.id,
            },
        )
        return FailoverResult(
            source_run=source,
            new_run=new_run,
            target=decision,
            portable=portable,
            degradation=degradation,
            checkpoint_id=cp.id,
            journal_note=note,
        )
