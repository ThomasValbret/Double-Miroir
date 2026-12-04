"""Étape 4 — contexte natif par fournisseur (post-129fac8).

Recettes : max 512, petite fenêtre, continuation outil, Unicode, image ;
dédup instructions ; admission figée ; enveloppes OA/Anthropic/Gemini ;
effort ≠ texte réponse ; overflow explicite.
"""

from __future__ import annotations

from uuid import uuid4

from double_miroir.adapters.providers.base import CompatibilityPack, ProviderCapabilities
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider, PACK as ALPHA_PACK
from double_miroir.adapters.providers.packs import anthropic_pack, gemini_pack, openai_pack
from double_miroir.adapters.providers.request_body import (
    encode_native_wire,
    prepare_request_body,
)
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.generation import resolve_generation_budget
from double_miroir.domain.states import RunState


def _svc(gateway: ProviderGateway | None = None) -> ConversationService:
    return ConversationService(
        gateway=gateway,
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        ),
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


def test_max_512_caps_explicit_ceiling():
    mock = MockAlphaProvider(
        pack=_pack(context_tokens=100_000, max_output_tokens=512, model="tiny")
    )
    gateway = ProviderGateway(register_http=False)
    gateway.register(mock)
    svc = _svc(gateway)
    profile, _ = svc.bootstrap_profile(email="c512@ex.com", display_name="C")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="plafond",
        provider="mock-alpha",
        max_output_tokens=32_768,
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    locked = svc.orchestrator.working_memory(run.id)["locked_inference"]
    assert locked["effective_ceiling"] == 512
    assert locked["ceiling_requested"] == 32_768
    assert mock.last_max_tokens == 512


def test_small_window_overflow_refuses_explicitly():
    mock = MockAlphaProvider(pack=_pack(context_tokens=4096, max_output_tokens=4096))
    gateway = ProviderGateway(register_http=False)
    gateway.register(mock)
    svc = _svc(gateway)
    profile, _ = svc.bootstrap_profile(email="ow@ex.com", display_name="O")
    project = svc.workspace.create_project(owner_profile_id=profile.id, name="P")
    project.instructions = "DIRECTIVE " + ("X" * 20_000)
    project.instructions_version = "project:v1"
    svc.workspace._projects[project.id] = project
    conv = svc.create_conversation(profile_id=profile.id, project_id=project.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="Y" * (9290 * 4),
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    assert mock.stream_call_count == 0
    assert svc.get_run(run.id).state is RunState.REFUSED
    budget = svc.orchestrator.working_memory(run.id).get("generation_budget") or {}
    assert budget.get("fits") is False
    assert budget.get("adjustment_reason") == "input_exceeds_window"


def test_tool_continuation_rebudgets_native_body():
    mock = MockAlphaProvider(pack=_pack(context_tokens=128_000, max_output_tokens=2048))
    gateway = ProviderGateway(register_http=False)
    gateway.register(mock)
    svc = _svc(gateway)
    profile, _ = svc.bootstrap_profile(email="tc@ex.com", display_name="T")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="bonjour",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    working = svc.orchestrator.working_memory(run.id)
    before = working.get("provider_body_chars") or 0
    before_hash = working.get("provider_request_hash")
    messages = list(working.get("provider_messages") or [])
    messages.append(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "search.cited", "arguments": "{}"},
                }
            ],
        }
    )
    messages.append(
        {
            "role": "tool",
            "tool_call_id": "c1",
            "name": "search.cited",
            "content": "HIT " + ("Z" * 4000),
        }
    )
    working["provider_messages"] = messages
    svc._rebudget_after_body_change(run.id, call_index=1)
    after = svc.orchestrator.working_memory(run.id)
    assert after["provider_body_chars"] > before
    assert after["provider_request_hash"] != before_hash
    assert after["context_manifest"]["call_index"] == 1


def test_unicode_preserved_in_prepared_body():
    text = "café — naïve 日本語 🚀"
    prepared = prepare_request_body(
        dialect="openai-tools",
        provider="openai",
        model="gpt",
        messages=[{"role": "user", "content": text}],
        max_tokens=64,
    )
    assert text.encode("utf-8") in prepared.body_bytes
    assert "\\u" not in prepared.body_bytes.decode("utf-8")


def test_image_parts_raise_estimate_and_count():
    data_url = "data:image/png;base64," + ("B" * 5000)
    with_img = prepare_request_body(
        dialect="openai-tools",
        provider="mock-alpha",
        model="m",
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "couleur?"},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
        max_tokens=64,
    )
    assert with_img.breakdown.image_count == 1
    assert with_img.breakdown.image_chars > 1000
    assert with_img.tokens_est > 100
    assert with_img.measure_quality == "conservative_chars_div4"


def test_native_encoders_openai_anthropic_gemini_distinct():
    messages = [
        {"role": "system", "layer": "platform", "content": "POLICY"},
        {"role": "user", "layer": "current", "content": "ping"},
    ]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "search.cited",
                "description": "s",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    oa = prepare_request_body(
        dialect=openai_pack(model="gpt").tool_dialect,
        provider="openai",
        model="gpt",
        messages=messages,
        tools=tools,
        max_tokens=128,
    )
    an = prepare_request_body(
        dialect=anthropic_pack(model="claude").tool_dialect,
        provider="anthropic",
        model="claude",
        messages=messages,
        tools=tools,
        max_tokens=128,
    )
    ge = prepare_request_body(
        dialect=gemini_pack(model="gemini").tool_dialect,
        provider="gemini",
        model="gemini",
        messages=messages,
        tools=tools,
        max_tokens=128,
    )
    assert oa.envelope.get("kind") == "openai"
    assert an.envelope.get("kind") == "anthropic"
    assert ge.envelope.get("kind") == "gemini"
    assert oa.body_hash != an.body_hash != ge.body_hash
    assert an.native_system
    assert ge.native_system
    # Anthropic tools are input_schema-shaped.
    assert an.tools_wire and "input_schema" in an.tools_wire[0]
    # Gemini tools are parameters-shaped decls.
    assert ge.tools_wire and "parameters" in ge.tools_wire[0]


def test_project_profile_instructions_deduped_once():
    """Package layers + builder must not double-inject the same project/profile text."""
    mock = MockAlphaProvider(pack=_pack(context_tokens=128_000, max_output_tokens=2048))
    gateway = ProviderGateway(register_http=False)
    gateway.register(mock)
    svc = _svc(gateway)
    profile, _ = svc.bootstrap_profile(email="dedup@ex.com", display_name="D")
    marker = "DIRECTIVE_FICTIVE_824"
    project = svc.workspace.create_project(owner_profile_id=profile.id, name="Sci")
    project.instructions = marker
    project.instructions_version = "project:directive824"
    svc.workspace._projects[project.id] = project
    conv = svc.create_conversation(profile_id=profile.id, project_id=project.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="hi",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    blob = "\n".join(str(m.get("content") or "") for m in mock.last_messages)
    assert blob.count(marker) == 1


def test_admission_freezes_text_prefix_revisions_model_connection_rights():
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email="adm@ex.com", display_name="A")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="texte figé",
        provider="mock-alpha",
        start_executor=False,
    )
    snap = svc.orchestrator.working_memory(run.id)["transcript_snapshot"]
    assert snap["content"] == "texte figé"
    assert snap["provider"] == "mock-alpha"
    assert snap["model"]
    assert "instruction_versions" in snap
    assert "instruction_prefix" in snap
    assert "prompt_hash" in snap
    assert snap["rights"]["profile_id"] == str(profile.id)
    assert "capabilities" in snap["rights"]


def test_portable_switch_openai_anthropic_gemini_local():
    svc = _svc()
    profile, _ = svc.bootstrap_profile(email="port@ex.com", display_name="P")
    conv = svc.create_conversation(profile_id=profile.id)
    run1, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="hello",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run1.id))
    run2, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="suite",
        provider="mock-beta",
        start_executor=False,
    )
    working = svc.orchestrator.working_memory(run2.id)
    assert working.get("portable_switch") is True
    # Native encode helpers cover OA/Anthropic/Gemini shapes for the portable fil.
    for dialect in ("openai-tools", "anthropic-tools", "gemini-tools"):
        native = encode_native_wire(
            dialect,
            [{"role": "user", "content": "suite"}],
            None,
        )
        assert native["messages"]


def test_effort_not_mixed_into_answer_text():
    """Effort/thinking stays in envelope options — never assistant content."""
    prepared = prepare_request_body(
        dialect="openai-tools",
        provider="openai",
        model="o",
        messages=[{"role": "user", "content": "hi"}],
        max_tokens=64,
        options={"reasoning_effort": "high", "thinking": {"type": "enabled"}},
    )
    assert prepared.envelope.get("reasoning_effort") == "high"
    assert prepared.breakdown.effort_chars > 0
    wire_text = " ".join(
        str(m.get("content") or "") for m in prepared.messages_wire if m.get("role") != "system"
    )
    assert "reasoning_effort" not in wire_text
    assert "high" not in wire_text or wire_text == "hi"


def test_inherit_auto_explicit_ceiling_and_requested_effective():
    b = resolve_generation_budget(
        context_tokens=200_000,
        input_tokens=10,
        profile_ceiling=4096,
        thread_ceiling="inherit",
        turn_ceiling="auto",
        provider_max_output=65_536,
    )
    assert b.ceiling_source == "auto"
    assert b.requested_output == 32_768
    assert b.effective_ceiling == 32_768

    b2 = resolve_generation_budget(
        context_tokens=200_000,
        input_tokens=10,
        turn_ceiling=40_000,
        provider_max_output=65_536,
    )
    assert b2.requested_output == 40_000
    assert b2.effective_ceiling == 40_000

    b3 = resolve_generation_budget(
        context_tokens=200_000,
        input_tokens=10,
        turn_ceiling=40_000,
        provider_max_output=512,
    )
    assert b3.requested_output == 40_000
    assert b3.effective_ceiling == 512
    assert "capped_by_model_max" in b3.adjustment_reason
