"""Contre-audit lot 3 — plafond / budget / contexte.

Recette Notion : 4096/9290 refuse sans appel ; modèle 512 respecté ;
overrides profil→fil→tour ; dédup instructions projet ; manifeste par appel ;
corps réel = vérité budget ; Settings Auto/32768+.
"""

from __future__ import annotations

from pathlib import Path

from double_miroir.adapters.providers.base import CompatibilityPack, ProviderCapabilities
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider, PACK as ALPHA_PACK
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.generation import (
    AUTO_CEILING,
    InvalidCeilingError,
    parse_ceiling_value,
    resolve_generation_budget,
)
from double_miroir.domain.states import RunState


def _svc(gateway: ProviderGateway | None = None, **kwargs) -> ConversationService:
    return ConversationService(
        gateway=gateway,
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        ),
        **kwargs,
    )


def _pack(
    *,
    context_tokens: int,
    max_output_tokens: int | None = None,
    model: str = "alpha-echo",
) -> CompatibilityPack:
    return CompatibilityPack(
        provider="mock-alpha",
        model=model,
        capabilities=ProviderCapabilities(
            streaming=True,
            tools=True,
            context_tokens=context_tokens,
            max_output_tokens=max_output_tokens,
        ),
        prompt_adaptation=ALPHA_PACK.prompt_adaptation,
        tool_dialect=ALPHA_PACK.tool_dialect,
        supported_tools=ALPHA_PACK.supported_tools,
    )


def test_auto_ceiling_32768_and_beyond_when_window_allows():
    b = resolve_generation_budget(context_tokens=200_000, input_tokens=100)
    assert b.ceiling_raw == "auto"
    assert b.output_tokens == AUTO_CEILING
    # Explicit beyond Auto still allowed when window permits (no model max).
    b2 = resolve_generation_budget(
        context_tokens=200_000,
        input_tokens=100,
        turn_ceiling=65_536,
    )
    assert b2.ceiling_source == "turn"
    assert b2.output_tokens == 65_536


def test_overrides_profile_thread_turn_and_explicit_auto():
    b = resolve_generation_budget(
        context_tokens=100_000,
        input_tokens=10,
        profile_ceiling=4096,
        thread_ceiling=8000,
        turn_ceiling=12000,
    )
    assert b.ceiling_source == "turn"
    assert b.output_tokens == 12000

    b_thread = resolve_generation_budget(
        context_tokens=100_000,
        input_tokens=10,
        profile_ceiling=4096,
        thread_ceiling=8000,
    )
    assert b_thread.ceiling_source == "thread"

    # Explicit Auto at turn beats parent numbers.
    b_auto = resolve_generation_budget(
        context_tokens=100_000,
        input_tokens=10,
        profile_ceiling=4096,
        thread_ceiling=8000,
        turn_ceiling="auto",
    )
    assert b_auto.ceiling_source == "auto"
    assert b_auto.ceiling_raw == "auto"


def test_invalid_ceiling_errors_not_silent_auto():
    try:
        parse_ceiling_value("pas-un-nombre")
        assert False, "expected InvalidCeilingError"
    except InvalidCeilingError:
        pass


def test_model_max_512_caps_explicit_32768():
    """Témoin audit : max_tokens=32768 ne doit plus atteindre le provider."""
    mock = MockAlphaProvider(
        pack=_pack(context_tokens=100_000, max_output_tokens=512, model="tiny-out")
    )
    gateway = ProviderGateway(register_http=False)
    gateway.register(mock)
    svc = _svc(gateway=gateway)
    profile, _ = svc.bootstrap_profile(email="cap512@ex.com", display_name="C")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="plafond explicite 32768",
        provider="mock-alpha",
        max_output_tokens=32_768,
        start_executor=False,
    )
    locked = svc.orchestrator.working_memory(run.id)["locked_inference"]
    assert locked["main_max_tokens"] == 512
    assert locked.get("provider_max_output") == 512
    assert "capped_by_model_max" in str(locked.get("adjustment_reason") or "")
    list(svc.stream_run(run.id))
    assert mock.stream_call_count == 1
    assert mock.last_max_tokens == 512
    assert svc.get_run(run.id).state is RunState.COMPLETE


def test_window_4096_input_9290_refuses_without_provider_call():
    """Témoin audit : 9290 tokens d'entrée sur fenêtre 4096 → REFUSED, 0 appel."""
    mock = MockAlphaProvider(pack=_pack(context_tokens=4096, max_output_tokens=4096))
    gateway = ProviderGateway(register_http=False)
    gateway.register(mock)
    svc = _svc(gateway=gateway)
    profile, _ = svc.bootstrap_profile(email="overflow@ex.com", display_name="O")
    project = svc.workspace.create_project(
        owner_profile_id=profile.id, name="Sciences"
    )
    # Inflate prompt layers so body estimate ≈ 9290+ tokens (~37k chars).
    project.instructions = "DIRECTIVE_FICTIVE_824 " + ("X" * 20_000)
    project.instructions_version = "project:directive824"
    svc.workspace._projects[project.id] = project
    conv = svc.create_conversation(profile_id=profile.id, project_id=project.id)
    # User message alone ~ 9290 tokens if counted alone; plus system → clearly over.
    huge = "Y" * (9290 * 4)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content=huge,
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    assert mock.stream_call_count == 0
    assert svc.get_run(run.id).state is RunState.REFUSED
    working = svc.orchestrator.working_memory(run.id)
    assert working.get("refuse_reason") or working.get("finish_reason") == "context_overflow"
    budget = working.get("generation_budget") or {}
    assert budget.get("fits") is False
    assert working.get("provider_body_chars", 0) > 30_000


def test_project_instruction_deduped_once_in_provider_body():
    mock = MockAlphaProvider(pack=_pack(context_tokens=128_000))
    gateway = ProviderGateway(register_http=False)
    gateway.register(mock)
    svc = _svc(gateway=gateway)
    profile, _ = svc.bootstrap_profile(email="dedup@ex.com", display_name="D")
    project = svc.workspace.create_project(
        owner_profile_id=profile.id, name="Sciences"
    )
    marker = "DIRECTIVE_FICTIVE_824"
    project.instructions = marker
    project.instructions_version = "project:directive824"
    svc.workspace._projects[project.id] = project
    conv = svc.create_conversation(profile_id=profile.id, project_id=project.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="ping",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    blob = "\n".join(str(m.get("content") or "") for m in mock.last_messages)
    assert blob.count(marker) == 1


def test_profile_thread_turn_persist_and_spa_wiring():
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email="persist@ex.com", display_name="P")
    svc.set_profile_ceiling(profile.id, 32_768)
    assert svc.workspace.get_profile(profile.id).generation_ceiling == "32768"
    conv = svc.create_conversation(profile_id=profile.id)
    svc.set_thread_ceiling(conv.id, profile.id, "auto")
    assert svc.workspace.get_conversation(conv.id, actor=profile.id).generation_ceiling == "auto"
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="tour 91",
        provider="mock-alpha",
        max_output_tokens=91,
        start_executor=False,
    )
    locked = svc.orchestrator.working_memory(run.id)["locked_inference"]
    assert locked["ceiling_source"] == "turn"
    assert locked["main_max_tokens"] == 91

    # SPA / API wiring: composeur + réglages exposent le plafond.
    root = Path(__file__).resolve().parents[1]
    app_js = (root / "src/double_miroir/adapters/http/static/app.js").read_text()
    index = (root / "src/double_miroir/adapters/http/static/index.html").read_text()
    assert "max_output_tokens" in app_js
    assert "chat-ceiling" in index
    assert "ceiling-form" in index
    assert "generation_ceiling" in app_js


def test_manifest_per_call_tracks_body_truth():
    mock = MockAlphaProvider(pack=_pack(context_tokens=128_000, max_output_tokens=2048))
    gateway = ProviderGateway(register_http=False)
    gateway.register(mock)
    svc = _svc(gateway=gateway)
    profile, _ = svc.bootstrap_profile(email="manifest@ex.com", display_name="M")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="bonjour manifeste",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    working = svc.orchestrator.working_memory(run.id)
    manifest = working["context_manifest"]
    assert manifest["assembly_hash"]
    assert manifest["provider_request_hash"]
    assert manifest.get("call_index") == 0
    assert manifest.get("body_chars", 0) > 0
    assert working["provider_request_hash"] == manifest["provider_request_hash"]
    # Body estimate matches generation input.
    assert working["generation_budget"]["input_tokens"] == manifest["body_tokens_est"]
    assert working.get("transcript_snapshot", {}).get("user_message_id")


def test_two_simulated_models_native_ceiling_fields():
    """Deux packs simulés : 32768 accepté ; second au-delà."""
    mock_a = MockAlphaProvider(
        pack=_pack(context_tokens=200_000, max_output_tokens=32_768, model="roomy-32k")
    )
    mock_b = MockAlphaProvider(
        pack=_pack(context_tokens=200_000, max_output_tokens=65_536, model="roomy-64k")
    )
    # Distinct provider keys via pack.provider — register under mock-alpha with swap.
    for mock, ceiling in ((mock_a, 32_768), (mock_b, 65_536)):
        gateway = ProviderGateway(register_http=False)
        gateway.register(mock)
        svc = _svc(gateway=gateway)
        profile, _ = svc.bootstrap_profile(
            email=f"{mock.pack.model}@ex.com", display_name=mock.pack.model
        )
        conv = svc.create_conversation(profile_id=profile.id)
        run, _ = svc.send_message(
            conversation_id=conv.id,
            actor=profile.id,
            content="long",
            provider="mock-alpha",
            max_output_tokens=ceiling,
            start_executor=False,
        )
        list(svc.stream_run(run.id))
        assert mock.last_max_tokens == ceiling
