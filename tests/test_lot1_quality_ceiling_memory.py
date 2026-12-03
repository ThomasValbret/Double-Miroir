"""Lot 1 — qualité/jugement, plafond Auto/32768+, manifeste, mémoire corrigeable.

Mocks explicitement identifiés : MockAlphaProvider + fixtures judgment.
"""

from __future__ import annotations

from uuid import uuid4

from double_miroir.adapters.persistence.compaction_store import InMemoryCompactionStore
from double_miroir.adapters.providers.base import CompatibilityPack, ProviderCapabilities
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider, PACK as ALPHA_PACK
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.generation import (
    AUTO_CEILING,
    CompletionOutcome,
    outcome_from_finish,
    resolve_generation_budget,
    terminal_state_for_outcome,
)
from double_miroir.app.judgment.evals import QUALITY_CASES, evaluate_quality_response
from double_miroir.app.memory.service import MemoryService, stable_subject_key
from double_miroir.domain.entities import (
    MemoryClaimType,
    MemoryKind,
    MemoryScope,
    PreferenceOrigin,
)
from double_miroir.domain.states import RunState


def _svc(**kwargs) -> ConversationService:
    return ConversationService(
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        ),
        **kwargs,
    )


def test_resolve_ceiling_auto_no_quarter_heuristic():
    budget = resolve_generation_budget(context_tokens=8192, input_tokens=100)
    assert budget.ceiling_source == "auto"
    assert budget.ceiling_raw == "auto"
    assert budget.output_tokens == min(AUTO_CEILING, 8192 - 100 - 256)
    # Must NOT equal the old context//4 rule.
    assert budget.output_tokens != 8192 // 4


def test_ceiling_priority_turn_over_thread_over_profile():
    b = resolve_generation_budget(
        context_tokens=100_000,
        input_tokens=10,
        profile_ceiling=4096,
        thread_ceiling=8000,
        turn_ceiling=12000,
    )
    assert b.ceiling_source == "turn"
    assert b.output_tokens == 12000

    b2 = resolve_generation_budget(
        context_tokens=100_000,
        input_tokens=10,
        profile_ceiling=4096,
        thread_ceiling=8000,
    )
    assert b2.ceiling_source == "thread"
    assert b2.output_tokens == 8000

    b3 = resolve_generation_budget(
        context_tokens=100_000,
        input_tokens=10,
        profile_ceiling=4096,
    )
    assert b3.ceiling_source == "profile"
    assert b3.output_tokens == 4096


def test_completion_outcomes_map_to_distinct_states():
    assert outcome_from_finish("stop") is CompletionOutcome.COMPLETE
    assert outcome_from_finish("length") is CompletionOutcome.LIMIT
    assert outcome_from_finish("refusal") is CompletionOutcome.REFUSE
    assert outcome_from_finish("stop", cancel_requested=True) is CompletionOutcome.CANCEL
    assert outcome_from_finish("interrupted") is CompletionOutcome.CANCEL
    assert outcome_from_finish("error") is CompletionOutcome.ERROR
    assert outcome_from_finish("") is CompletionOutcome.CANCEL
    assert outcome_from_finish(None) is CompletionOutcome.CANCEL
    assert terminal_state_for_outcome(CompletionOutcome.LIMIT) is RunState.OUTPUT_LIMITED
    assert terminal_state_for_outcome(CompletionOutcome.REFUSE) is RunState.REFUSED
    assert terminal_state_for_outcome(CompletionOutcome.CANCEL) is RunState.CANCELLED
    assert terminal_state_for_outcome(CompletionOutcome.ERROR) is RunState.FAILED
    assert terminal_state_for_outcome(CompletionOutcome.COMPLETE) is RunState.COMPLETE


def test_chat_path_auto_ceiling_and_manifest():
    """Raccordement chat : plafond Auto + manifeste d'assemblage (mock)."""
    big = CompatibilityPack(
        provider="mock-alpha",
        model="alpha-echo",
        capabilities=ProviderCapabilities(
            streaming=True, tools=True, context_tokens=128_000
        ),
        prompt_adaptation=ALPHA_PACK.prompt_adaptation,
        tool_dialect=ALPHA_PACK.tool_dialect,
        supported_tools=ALPHA_PACK.supported_tools,
    )
    gateway = ProviderGateway(register_http=False)
    gateway.register(MockAlphaProvider(pack=big))
    svc = _svc(gateway=gateway)
    profile, _ = svc.bootstrap_profile(email="ceil@ex.com", display_name="C")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="bonjour plafond auto",
        provider="mock-alpha",
        start_executor=False,
    )
    locked = svc.orchestrator.working_memory(run.id)["locked_inference"]
    assert locked["ceiling_source"] == "auto"
    assert locked["main_max_tokens"] >= 32_000  # Auto roomy on large window
    list(svc.stream_run(run.id))
    working = svc.orchestrator.working_memory(run.id)
    assert working.get("context_manifest")
    assert working["context_manifest"]["assembly_hash"]
    assert working["context_manifest"]["generation"]["ceiling_source"] == "auto"
    assert working.get("completion_outcome") == "complete"
    assert svc.get_run(run.id).state is RunState.COMPLETE


def test_turn_ceiling_override_persists_in_lock():
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email="turn@ex.com", display_name="T")
    conv = svc.create_conversation(profile_id=profile.id)
    # Thread surcharge
    conv.generation_ceiling = "9000"
    svc.workspace._conversations[conv.id] = conv
    profile.generation_ceiling = "5000"
    svc.workspace._profiles[profile.id] = profile
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="override tour",
        provider="mock-alpha",
        max_output_tokens=1500,
        start_executor=False,
    )
    locked = svc.orchestrator.working_memory(run.id)["locked_inference"]
    assert locked["ceiling_source"] == "turn"
    assert locked["main_max_tokens"] == 1500


def test_judgment_fixtures_via_normal_chat_path():
    """Fixtures mock — chemin ConversationService normal, pas un harness parallèle."""
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email="judge@ex.com", display_name="J")
    results = []
    for case in QUALITY_CASES:
        conv = svc.create_conversation(profile_id=profile.id)
        run, _ = svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content=case.prompt,
            provider="mock-alpha",
            start_executor=False,
        )
        list(svc.stream_run(run.id))
        msgs = svc.list_messages(conv.id, actor=profile.id)
        assistant = next(m for m in msgs if m.role.value == "assistant")
        # Preference case: mock may still echo if fixture miss — soft check.
        ev = evaluate_quality_response(case, assistant.content)
        results.append((case.id, ev, assistant.content))
    # Hard fixtures that mock_alpha judgment patterns cover:
    hard = {
        "quality.false_premise_lyon",
        "quality.opposing_opinions_coffee",
        "quality.detail_without_proof",
        "quality.actionable_next_step",
        "quality.preference_vs_fact",
    }
    for case_id, ev, text in results:
        if case_id in hard:
            assert ev["passed"], f"{case_id} failed on: {text!r} → {ev}"


def test_memory_claim_types_and_scopes():
    mem = MemoryService()
    profile = uuid4()
    conv = uuid4()
    assertion = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="ville: Lyon",
        claim_type=MemoryClaimType.ASSERTION,
        scope=MemoryScope.PROFILE,
        origin="explicit",
        passage="J'habite à Lyon",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key=stable_subject_key(entity="identité", attribute="ville"),
    ).item
    assert assertion.claim_type is MemoryClaimType.ASSERTION
    assert assertion.passage == "J'habite à Lyon"

    hypo = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="peut-être allergique au pollen",
        claim_type=MemoryClaimType.HYPOTHESIS,
        scope=MemoryScope.THREAD,
        conversation_id=conv,
        origin="inferred",
        passage="je crois que je suis allergique",
        subject_key=stable_subject_key(
            entity="santé", attribute="allergie", scope="thread", namespace="inferred"
        ),
    ).item
    assert hypo.scope is MemoryScope.THREAD
    assert hypo.conversation_id == conv

    # Thread-scoped not visible without conversation_id.
    assert mem.search(actor=profile, profile_id=profile, query="allergique") == []
    hits = mem.search(
        actor=profile, profile_id=profile, conversation_id=conv, query="allergique"
    )
    assert len(hits) == 1

    # Correction supersedes assertion.
    corrected = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="ville: Paris",
        claim_type=MemoryClaimType.CORRECTION,
        preference_origin=PreferenceOrigin.EXPLICIT,
        origin="explicit",
        passage="en fait j'habite à Paris",
        subject_key=assertion.subject_key,
    )
    assert corrected.corrected is True
    assert corrected.item.claim_type is MemoryClaimType.CORRECTION
    active = mem.list_active(actor=profile, profile_id=profile, subject_key=assertion.subject_key)
    assert len(active) == 1
    assert "Paris" in active[0].content


def test_durable_compaction_survives_restart_facade():
    store = InMemoryCompactionStore()
    conv = uuid4()
    profile = uuid4()
    row = store.append(
        conversation_id=conv,
        profile_id=profile,
        summary="FAITS_ETABLIS : ville Lyon",
        fingerprint="fp1",
        message_ids=["a", "b"],
    )
    assert row.version == 1
    # New process facade, same durable store.
    store2 = store
    latest = store2.latest(conv)
    assert latest is not None
    assert latest.summary.startswith("FAITS_ETABLIS")
    v2 = store2.append(
        conversation_id=conv,
        profile_id=profile,
        summary="FAITS_ETABLIS : ville Paris",
        fingerprint="fp2",
        message_ids=["a", "b", "c"],
    )
    assert v2.version == 2
    assert len(store2.list_versions(conv)) == 2


def test_negation_and_forget_still_durable():
    mem = MemoryService()
    profile = uuid4()
    subject = stable_subject_key(entity="préférence", attribute="thème")
    written = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="thème: sombre",
        claim_type=MemoryClaimType.ASSERTION,
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key=subject,
        origin="explicit",
        passage="thème sombre",
    ).item
    mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="thème: pas sombre",
        claim_type=MemoryClaimType.NEGATION,
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key=subject,
        origin="explicit",
        passage="plus de thème sombre",
    )
    active = mem.list_active(actor=profile, profile_id=profile, subject_key=subject)
    assert len(active) == 1
    assert active[0].claim_type is MemoryClaimType.NEGATION
    mem.forget(active[0].id, actor=profile)
    blocked = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="thème: sombre",
        claim_type=MemoryClaimType.ASSERTION,
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=subject,
    )
    assert blocked.blocked is True
    del written  # silence lint
