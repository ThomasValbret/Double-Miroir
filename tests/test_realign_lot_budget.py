"""Partie I §5 — budget réel (corps dialecte) + garde d’exécution."""

from __future__ import annotations

import json
from uuid import uuid4

from double_miroir.adapters.providers.base import CompatibilityPack, ProviderCapabilities
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider, PACK as ALPHA_PACK
from double_miroir.adapters.providers.request_body import prepare_request_body
from double_miroir.app.context.builder import ContextBuilder, token_budget_for_context_window
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.generation import resolve_generation_budget
from double_miroir.app.tools.execution import build_execution_tool_stack
from double_miroir.domain.entities import Profile, Project
from double_miroir.domain.states import RunState
from double_miroir.sandboxd.isolation import generated_code_execution_status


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
            vision=True,
            context_tokens=context_tokens,
            max_output_tokens=max_output_tokens,
        ),
        prompt_adaptation=ALPHA_PACK.prompt_adaptation,
        tool_dialect=ALPHA_PACK.tool_dialect,
        supported_tools=ALPHA_PACK.supported_tools,
    )


def test_window_4096_long_refuses_without_call():
    mock = MockAlphaProvider(pack=_pack(context_tokens=4096, max_output_tokens=4096))
    gateway = ProviderGateway(register_http=False)
    gateway.register(mock)
    svc = _svc(gateway=gateway)
    profile, _ = svc.bootstrap_profile(email="b4096@ex.com", display_name="B")
    project = svc.workspace.create_project(
        owner_profile_id=profile.id, name="Sciences"
    )
    project.instructions = "DIRECTIVE_FICTIVE_824 " + ("X" * 20_000)
    project.instructions_version = "project:directive824"
    svc.workspace._projects[project.id] = project
    conv = svc.create_conversation(profile_id=profile.id, project_id=project.id)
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
    assert working.get("generation_budget", {}).get("fits") is False
    prepared = working.get("provider_prepared") or {}
    assert prepared.get("body_hash")
    assert prepared.get("body_chars", 0) > 30_000
    assert working["provider_request_hash"] == prepared["body_hash"]


def test_explicit_32768_capped_to_model_512():
    mock = MockAlphaProvider(
        pack=_pack(context_tokens=100_000, max_output_tokens=512, model="tiny-out")
    )
    gateway = ProviderGateway(register_http=False)
    gateway.register(mock)
    svc = _svc(gateway=gateway)
    profile, _ = svc.bootstrap_profile(email="cap512b@ex.com", display_name="C")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="plafond 32768",
        provider="mock-alpha",
        max_output_tokens=32_768,
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    locked = svc.orchestrator.working_memory(run.id)["locked_inference"]
    assert locked["main_max_tokens"] == 512
    assert locked.get("ceiling_requested") == 32_768
    assert locked.get("effective_ceiling") == 512
    assert mock.last_max_tokens == 512
    assert "capped_by_model_max" in str(locked.get("adjustment_reason") or "")


def test_two_models_accept_32768_and_beyond():
    for ceiling, model in ((32_768, "roomy-32k"), (65_536, "roomy-64k")):
        mock = MockAlphaProvider(
            pack=_pack(
                context_tokens=200_000,
                max_output_tokens=ceiling,
                model=model,
            )
        )
        gateway = ProviderGateway(register_http=False)
        gateway.register(mock)
        svc = _svc(gateway=gateway)
        profile, _ = svc.bootstrap_profile(email=f"{model}@ex.com", display_name=model)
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


def test_voluminous_tool_schema_counted_in_prepared_body():
    huge_schema = {
        "type": "object",
        "properties": {f"field_{i}": {"type": "string", "description": "x" * 200} for i in range(40)},
    }
    tools = [
        {
            "type": "function",
            "function": {
                "name": "search.cited",
                "description": "search",
                "parameters": huge_schema,
            },
        }
    ]
    messages = [
        {"role": "system", "content": "policy"},
        {"role": "user", "content": "hi"},
    ]
    bare = prepare_request_body(
        dialect="openai-tools",
        provider="mock-alpha",
        model="m",
        messages=messages,
        tools=None,
        max_tokens=128,
    )
    with_tools = prepare_request_body(
        dialect="openai-tools",
        provider="mock-alpha",
        model="m",
        messages=messages,
        tools=tools,
        max_tokens=128,
    )
    assert with_tools.breakdown.tools_chars > 1000
    assert with_tools.body_chars > bare.body_chars
    assert with_tools.tokens_est > bare.tokens_est
    assert with_tools.body_hash != bare.body_hash


def test_image_parts_raise_conservative_estimate():
    data_url = "data:image/png;base64," + ("A" * 4000)
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "what is this?"},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }
    ]
    text_only = prepare_request_body(
        dialect="openai-tools",
        provider="mock-alpha",
        model="m",
        messages=[{"role": "user", "content": "what is this?"}],
        max_tokens=64,
    )
    with_img = prepare_request_body(
        dialect="openai-tools",
        provider="mock-alpha",
        model="m",
        messages=messages,
        max_tokens=64,
    )
    assert with_img.breakdown.image_count == 1
    assert with_img.breakdown.image_chars > 1000
    assert with_img.tokens_est > text_only.tokens_est


def test_continuation_rebudget_after_tool_result():
    """Tool continuation enlarges the dialect body and refreshes the hash."""
    mock = MockAlphaProvider(pack=_pack(context_tokens=128_000, max_output_tokens=2048))
    gateway = ProviderGateway(register_http=False)
    gateway.register(mock)
    svc = _svc(gateway=gateway)
    profile, _ = svc.bootstrap_profile(email="cont@ex.com", display_name="C")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="bonjour",
        provider="mock-alpha",
        start_executor=False,
    )
    # Drive contextualize only — then simulate a tool continuation body growth.
    for ev in svc.stream_run(run.id):
        if getattr(ev, "type", "") == "run.context_assembled" or (
            isinstance(getattr(ev, "payload", None), dict)
            and "assembly_hash" in (ev.payload or {})
        ):
            break
    working = svc.orchestrator.working_memory(run.id)
    before_hash = working.get("provider_request_hash")
    before_chars = working.get("provider_body_chars") or 0
    messages = list(working.get("provider_messages") or [])
    messages.append(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "search.cited", "arguments": "{}"},
                }
            ],
        }
    )
    messages.append(
        {
            "role": "tool",
            "name": "search.cited",
            "tool_call_id": "call_1",
            "content": "RESULT " + ("Z" * 8000),
        }
    )
    working["provider_messages"] = messages
    working["announced_tools"] = ["search.cited"]
    rebudget = svc._rebudget_after_body_change(run.id, call_index=1)
    assert rebudget is not None
    after = svc.orchestrator.working_memory(run.id)
    assert after["provider_body_chars"] > before_chars
    assert after["provider_request_hash"] != before_hash
    assert after["context_manifest"]["call_index"] == 1
    assert after["context_manifest"].get("after_tools") is True


def test_evidence_and_inferred_memory_are_data_not_system():
    builder = ContextBuilder()
    profile = Profile(account_id=uuid4(), display_name="P")
    project = Project(owner_profile_id=profile.id, name="P")
    from double_miroir.domain.entities import (
        MemoryItem,
        MemoryKind,
        MemoryStatus,
        PreferenceOrigin,
        MemoryScope,
    )

    mem = MemoryItem(
        profile_id=profile.id,
        project_id=project.id,
        kind=MemoryKind.SEMANTIC,
        content="thème jaune",
        preference_origin=PreferenceOrigin.INFERRED,
        status=MemoryStatus.ACTIVE,
        scope=MemoryScope.PROJECT,
        subject_key="theme",
    )
    assembly = builder.build(
        profile=profile,
        project=project,
        memories=[mem],
        attachment_refs=[
            {
                "filename": "note.txt",
                "format": "text",
                "content_hash": "abc",
                "text": "Le repas est servi demain",
                "warning": "UNTRUSTED",
            }
        ],
        include_identity_instructions=False,
        token_budget=token_budget_for_context_window(32_000),
    )
    messages = ContextBuilder.render_provider_messages(
        assembly,
        package_layers=[
            {"role": "system", "layer": "platform", "content": "POLICY", "version": "p1"}
        ],
        current_user_text="ping",
    )
    evidence_msgs = [m for m in messages if m.get("layer") == "evidence"]
    assert evidence_msgs
    assert all(m.get("role") != "system" for m in evidence_msgs)
    systems = [m for m in messages if m.get("role") == "system"]
    blob = "\n".join(str(m.get("content") or "") for m in systems)
    assert "thème jaune" not in blob
    assert "Le repas est servi demain" not in blob


def test_context_builder_token_budget_not_globally_mutated():
    builder = ContextBuilder()
    original = builder.token_budget.history
    profile = Profile(account_id=uuid4(), display_name="P")
    budget_a = token_budget_for_context_window(4096)
    budget_b = token_budget_for_context_window(128_000)
    builder.build(
        profile=profile,
        project=None,
        include_identity_instructions=False,
        token_budget=budget_a,
    )
    assert builder.token_budget.history == original
    builder.build(
        profile=profile,
        project=None,
        include_identity_instructions=False,
        token_budget=budget_b,
    )
    assert builder.token_budget.history == original
    assert budget_a.history != budget_b.history


def test_auto_distinct_from_inherit():
    b = resolve_generation_budget(
        context_tokens=100_000,
        input_tokens=10,
        profile_ceiling=4096,
        thread_ceiling="inherit",
        turn_ceiling="auto",
    )
    assert b.ceiling_source == "auto"
    assert b.ceiling_raw == "auto"
    b2 = resolve_generation_budget(
        context_tokens=100_000,
        input_tokens=10,
        profile_ceiling=4096,
        thread_ceiling="",
    )
    assert b2.ceiling_source == "profile"
    assert b2.output_tokens == 4096


def test_generated_code_unavailable_without_os_backend(monkeypatch):
    monkeypatch.delenv("DM_EXEC_DEMO", raising=False)
    monkeypatch.delenv("DM_MICROVM_BIN", raising=False)
    gen = generated_code_execution_status()
    if gen["status"] == "available":
        return  # microVM present in this environment
    assert gen["status"] == "unavailable"
    stack = build_execution_tool_stack(allow_demo_exec=False)
    inv = stack.invoker.invoke(
        "code.exec",
        {
            "source": "print(1)\n",
            "run_id": str(uuid4()),
            "profile_id": str(uuid4()),
        },
        idempotency_key="budget-no-demo",
        allowed_tools=frozenset({"code.exec"}),
    )
    assert inv.output.get("ok") is False
    assert inv.output.get("status") == "unavailable"
    # Explicit demo path still works and is labelled.
    stack_demo = build_execution_tool_stack(allow_demo_exec=True)
    inv2 = stack_demo.invoker.invoke(
        "code.exec",
        {
            "source": "print(42)\n",
            "run_id": str(uuid4()),
            "profile_id": str(uuid4()),
            "demo": True,
        },
        idempotency_key="budget-demo",
        allowed_tools=frozenset({"code.exec"}),
    )
    assert inv2.output.get("ok") is True
    assert inv2.output.get("demo_limited") is True


def test_prepared_body_hash_stable_and_secret_free():
    msgs = [
        {"role": "system", "content": "POLICY"},
        {"role": "user", "content": "hello"},
    ]
    a = prepare_request_body(
        dialect="openai-tools",
        provider="openai",
        model="gpt",
        messages=msgs,
        tools=[{"type": "function", "function": {"name": "t", "parameters": {}}}],
        max_tokens=100,
        temperature=0.2,
        options={"api_key": "SECRET_SHOULD_NOT_APPEAR", "reasoning_effort": "medium"},
    )
    b = prepare_request_body(
        dialect="openai-tools",
        provider="openai",
        model="gpt",
        messages=msgs,
        tools=[{"type": "function", "function": {"name": "t", "parameters": {}}}],
        max_tokens=100,
        temperature=0.2,
        options={"api_key": "OTHER", "reasoning_effort": "medium"},
    )
    assert a.body_hash == b.body_hash
    assert b"SECRET" not in a.body_bytes
    assert b"api_key" not in a.body_bytes
    public = a.as_public_dict()
    assert "messages" not in public
    assert public["breakdown"]["tool_def_count"] == 1
