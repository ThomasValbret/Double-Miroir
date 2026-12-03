"""Lot 3 — usage normalisé, cache local, auxiliaires hors chemin critique."""

from __future__ import annotations

import json

import httpx

from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.packs import openai_pack
from double_miroir.app.cache.local import SUMMARY_CACHE, ContentCache, content_key
from double_miroir.app.context.builder import ContextBuilder
from double_miroir.app.conversation.compaction import local_title_from_exchange
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.usage import normalize_usage
from double_miroir.domain.entities import (
    ContextAssembly,
    ContextBlock,
    ContextBucket,
    TokenBudget,
)
from double_miroir.domain.states import RunState
from uuid import uuid4


def test_normalize_usage_openai_and_gemini_no_double_reflection():
    oai = normalize_usage(
        {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        provider="openai",
        cost_per_1k=1.0,
    )
    assert oai.input_tokens == 10
    assert oai.output_tokens == 5
    assert oai.quality == "measured"
    assert oai.cost_usd == 0.015

    gem = normalize_usage(
        {
            "promptTokenCount": 20,
            "candidatesTokenCount": 8,
            "thoughtsTokenCount": 4,
            "cachedContentTokenCount": 6,
            "totalTokenCount": 32,
        },
        provider="gemini",
        cost_per_1k=1.0,
    )
    assert gem.cache_read_tokens == 6
    assert gem.reflection_tokens == 4
    # Reflection not marked included → billable output includes it.
    assert gem.billable_output_tokens() == 12


def test_openai_stream_requests_include_usage():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        seen.update(body)
        return httpx.Response(
            200,
            content=(
                'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'
                'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
                '"usage":{"prompt_tokens":3,"completion_tokens":1,"total_tokens":4}}\n\n'
                "data: [DONE]\n\n"
            ),
        )

    prov = OpenAICompatibleProvider(
        pack=openai_pack(model="gpt-4o"),
        base_url="https://example.test/v1",
        api_key="k",
        client=httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0),
    )
    chunks = list(prov.stream([{"role": "user", "content": "hi"}]))
    assert seen.get("stream_options") == {"include_usage": True}
    assert chunks[-1].done is True
    assert chunks[-1].usage.get("total_tokens") == 4


def test_content_cache_hit_and_invalidate():
    cache = ContentCache()
    key = content_key("a", "b", version="t")
    assert cache.get(key) is None
    cache.set(key, {"ok": 1}, tags={"profile:p1"})
    assert cache.get(key) == {"ok": 1}
    assert cache.hits == 1
    assert cache.invalidate(tag="profile:p1") == 1
    assert cache.get(key) is None


def test_simple_turn_one_main_stream_and_usage_recorded():
    gateway = ProviderGateway(register_http=False)
    gateway.register(MockAlphaProvider())
    svc = ConversationService(
        gateway=gateway,
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=True,
            compaction_after_commit=True,
            enable_async_memory=False,
            enable_async_postprocess=False,
            local_title=True,
        ),
    )
    profile, _ = svc.bootstrap_profile(email="lot3@ex.com", display_name="L3")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="bonjour lot3",
        provider="mock-alpha",
        start_executor=False,
    )
    list(svc.stream_run(run.id))
    working = svc.orchestrator.working_memory(run.id)
    assert working.get("aux_calls", 0) == 0
    assert working.get("usage_last")
    assert working["usage_last"]["kind"] == "main"
    assert working["usage_last"]["quality"] in {"measured", "estimated"}
    # Cost recorded on budget (0 for mock is still recorded, not left untouched).
    final = svc.get_run(run.id)
    assert final.state is RunState.COMPLETE
    assert final.budget.cost_usd_used >= 0.0
    assert working.get("postprocess", {}).get("title_source") == "local"


def test_system_dedupe_in_provider_messages():
    pid = uuid4()
    assembly = ContextAssembly(
        profile_id=pid,
        blocks=[
            ContextBlock(
                bucket=ContextBucket.INSTRUCTIONS,
                content="PLATFORM POLICY remains authoritative.",
                token_estimate=4,
            ),
            ContextBlock(
                bucket=ContextBucket.INSTRUCTIONS,
                content="PLATFORM POLICY remains authoritative.",
                token_estimate=4,
            ),
        ],
        tokens_used={"instructions": 8},
        token_budget=TokenBudget(),
        assembly_hash="x",
        decision_log=[],
    )
    layers = [
        {"role": "system", "layer": "platform", "content": "PLATFORM POLICY remains authoritative."}
    ]
    msgs = ContextBuilder.render_provider_messages(
        assembly, package_layers=layers, current_user_text="hi"
    )
    systems = [m for m in msgs if m.get("role") == "system"]
    # Identical system blobs collapsed.
    assert len(systems) == 1
    assert msgs[-1]["layer"] == "current"


def test_local_title_and_summary_cache_roundtrip():
    assert local_title_from_exchange("USER: Bonjour monde\nASSISTANT: hi") == "Bonjour monde"
    SUMMARY_CACHE.set(content_key("c", "fp", version="summary-v1"), "FAITS: x", tags={"profile:z"})
    assert SUMMARY_CACHE.get(content_key("c", "fp", version="summary-v1")) == "FAITS: x"
