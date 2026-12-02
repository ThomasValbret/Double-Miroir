"""Étape 2 — contexte unifié, fenêtre courte, instructions, chat simple."""

from __future__ import annotations

import os
from uuid import uuid4

from double_miroir.adapters.providers.base import CompatibilityPack, ProviderCapabilities
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider, PACK as ALPHA_PACK
from double_miroir.app.context.builder import ContextBuilder, token_budget_for_context_window
from double_miroir.app.conversation import ConversationService
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.domain.entities import Message, MessageRole, TokenBudget
from double_miroir.domain.states import RunState


def test_provider_messages_come_from_budgeted_assembly():
    svc = ConversationService(
        inference=ChatInferenceConfig(enable_intake_aux=False, enable_rewrite=False)
    )
    profile, _ = svc.bootstrap_profile(
        email="ctx@ex.com", display_name="C", instructions="Réponds en français."
    )
    project = svc.create_project(
        owner_profile_id=profile.id, name="P", instructions="Unité: métrique."
    )
    conv = svc.create_conversation(profile_id=profile.id, project_id=project.id)
    # Pad history so HISTORY budget truncation matters under a tiny window.
    for i in range(8):
        svc.workspace.append_message(
            conversation_id=conv.id,
            actor=profile.id,
            role=MessageRole.USER,
            content=("contrainte-" + str(i) + "-") * 40,
        )
        svc.workspace.append_message(
            conversation_id=conv.id,
            actor=profile.id,
            role=MessageRole.ASSISTANT,
            content=("ok-" + str(i) + "-") * 40,
        )

    tiny = CompatibilityPack(
        provider="mock-alpha",
        model="alpha-echo",
        capabilities=ProviderCapabilities(
            streaming=True, tools=True, context_tokens=900
        ),
        prompt_adaptation=ALPHA_PACK.prompt_adaptation,
        tool_dialect=ALPHA_PACK.tool_dialect,
        supported_tools=ALPHA_PACK.supported_tools,
    )
    gateway = ProviderGateway(register_http=False)
    gateway.register(MockAlphaProvider(pack=tiny))
    svc.gateway = gateway
    svc.context_builder.token_budget = token_budget_for_context_window(900)

    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="quelle unité?",
        provider="mock-alpha",
    )
    list(svc.stream_run(run.id))
    working = svc.orchestrator.working_memory(run.id)
    assert working["context_assembly_hash"]
    assert working["provider_request_hash"]
    messages = working["provider_messages"]
    assert messages[-1]["layer"] == "current"
    assert messages[-1]["content"] == "quelle unité?"
    # Rebuild from stored assembly hash path: history in provider msgs must be a
    # subset consistent with the budgeted history token use.
    history_msgs = [m for m in messages if m.get("layer") == "history"]
    assert working["context_tokens_used"]["history"] <= working["context_token_budget"]["history"]
    assert len(history_msgs) < 16  # truncated vs full 16 history messages
    # Profile/project constraints survive into the provider request.
    blob = "\n".join(m["content"] for m in messages)
    assert "métrique" in blob or "metric" in blob.lower() or "Unité" in blob or "unité" in blob.lower()
    assert "français" in blob.lower() or "francais" in blob.lower() or "Réponds" in blob


def test_profile_instructions_apply_on_next_turn():
    svc = ConversationService(
        inference=ChatInferenceConfig(enable_intake_aux=False, enable_rewrite=False)
    )
    profile, _ = svc.bootstrap_profile(email="inst@ex.com", display_name="I")
    conv = svc.create_conversation(profile_id=profile.id)
    run1, _ = svc.send_message(
        conversation_id=conv.id, actor=profile.id, content="ping", provider="mock-alpha"
    )
    list(svc.stream_run(run1.id))
    # Mutate profile instructions after turn 1.
    profile.instructions = "Signe chaque réponse avec <<ZED>>."
    profile.instructions_version = f"profile:{uuid4().hex[:8]}"
    svc.workspace._profiles[profile.id] = profile
    run2, _ = svc.send_message(
        conversation_id=conv.id, actor=profile.id, content="encore", provider="mock-alpha"
    )
    list(svc.stream_run(run2.id))
    blob = "\n".join(
        m["content"] for m in svc.orchestrator.working_memory(run2.id)["provider_messages"]
    )
    assert "<<ZED>>" in blob or "ZED" in blob


def test_simple_chat_without_aux_is_one_critical_stream():
    class CountingAlpha(MockAlphaProvider):
        def __init__(self) -> None:
            super().__init__()
            self.complete_calls = 0
            self.stream_calls = 0

        def complete(self, request):  # type: ignore[no-untyped-def]
            self.complete_calls += 1
            return super().complete(request)

        def stream(self, messages, **kwargs):  # type: ignore[no-untyped-def]
            self.stream_calls += 1
            yield from super().stream(messages, **kwargs)

    counter = CountingAlpha()
    gateway = ProviderGateway(register_http=False)
    gateway.register(counter)
    svc = ConversationService(
        gateway=gateway,
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        ),
    )
    profile, _ = svc.bootstrap_profile(email="simple@ex.com", display_name="S")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="bonjour",
        provider="mock-alpha",
    )
    list(svc.stream_run(run.id))
    assert svc.get_run(run.id).state is RunState.COMPLETE
    assert counter.complete_calls == 0
    assert counter.stream_calls == 1
    assert svc.orchestrator.working_memory(run.id).get("aux_calls", 0) == 0


def test_token_budget_scales_with_window():
    small = token_budget_for_context_window(800)
    large = token_budget_for_context_window(32_000)
    assert isinstance(small, TokenBudget)
    assert small.history < large.history
    assert small.history + small.memory + small.instructions < 800
