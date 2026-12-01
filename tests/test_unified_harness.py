"""Light smoke: HTTP provider mocks + single ReAct chat harness intake/post."""

from __future__ import annotations

import json

import httpx
import pytest

from double_miroir.adapters.providers import ProviderError, ProviderGateway
from double_miroir.adapters.providers.base import CompletionRequest
from double_miroir.adapters.providers.openai_compatible import (
    OpenAICompatibleProvider,
    default_openai_compat_pack,
)
from double_miroir.app.conversation import ChatInferenceConfig, ConversationService
from double_miroir.domain.states import RunState


def _mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0)


def test_openai_compatible_complete_and_stream_mock_http():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        assert body["model"] == "test-model"
        if body.get("stream"):
            lines = [
                'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n',
                'data: {"choices":[{"delta":{"content":" world"},"finish_reason":"stop"}]}\n\n',
                "data: [DONE]\n\n",
            ]
            return httpx.Response(200, content="".join(lines))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"total_tokens": 3},
            },
        )

    pack = default_openai_compat_pack(
        provider="openai-compatible",
        model="test-model",
        prompt_adaptation="test",
    )
    provider = OpenAICompatibleProvider(
        pack=pack,
        base_url="https://example.test/v1",
        api_key="k",
        client=_mock_client(handler),
    )

    result = provider.complete(
        CompletionRequest(
            messages=[{"role": "user", "content": "hi"}],
            temperature=0,
            max_tokens=32,
        )
    )
    assert result.text == "ok"

    texts = [c.text for c in provider.stream([{"role": "user", "content": "hi"}]) if not c.done]
    assert "".join(texts) == "hello world"


def test_openai_compatible_maps_http_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="nope")

    pack = default_openai_compat_pack(provider="openai", model="m", prompt_adaptation="x")
    provider = OpenAICompatibleProvider(
        pack=pack,
        base_url="https://example.test/v1",
        api_key="bad",
        client=_mock_client(handler),
    )
    with pytest.raises(ProviderError):
        provider.complete(CompletionRequest(messages=[{"role": "user", "content": "x"}]))


def test_gateway_keeps_mocks_without_http_env():
    gateway = ProviderGateway(register_http=True)
    names = {p.provider for p in gateway.list_packs()}
    assert {"mock-alpha", "mock-beta", "mock-gamma"} <= names


def test_single_harness_intake_stream_postprocess():
    svc = ConversationService(
        inference=ChatInferenceConfig(
            enable_rewrite=True,
            enable_compaction=True,
            enable_async_memory=True,
            enable_async_postprocess=True,
            compaction_trigger_turns=100,
            aux_provider="mock-gamma",
        )
    )
    profile, _ = svc.bootstrap_profile(email="u@ex.com", display_name="U")
    conv = svc.create_conversation(profile_id=profile.id, title="")
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="Bonjour, explique les checkpoints",
        provider="mock-alpha",
    )
    events = list(svc.stream_run(run.id))
    types = [e.event_type for e in events]
    assert "run.intake" in types
    assert "run.context_assembled" in types
    assert "message.token" in types
    assert "run.postprocess" in types
    run = svc.get_run(run.id)
    assert run.state is RunState.COMPLETE
    post = svc.postprocess_for(run.id)
    assert "title" in post
    assert "suggestions" in post
    working = svc.orchestrator.working_memory(run.id)
    assert working.get("intent")
    assert working.get("system_skeleton")
