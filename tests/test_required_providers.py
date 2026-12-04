"""CI mocks: adapted packs + auto pack switch for required live providers."""

from __future__ import annotations

import json

import httpx
import pytest

from double_miroir.adapters.providers.anthropic import AnthropicProvider
from double_miroir.adapters.providers.base import CompletionRequest
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.packs import (
    REQUIRED_LIVE_PROVIDERS,
    anthropic_pack,
    mistral_pack,
    openai_compatible_pack,
    openai_pack,
)
from double_miroir.adapters.providers.required import require_production_ready, status_for
from double_miroir.adapters.providers.tool_dialect import prepare_tools_for_pack
from double_miroir.app.conversation import ConversationService
from double_miroir.domain.states import RunState


def _mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0)


def test_required_packs_are_distinct():
    o = openai_pack(model="gpt-4o")
    a = anthropic_pack(model="claude-sonnet-4-5")
    m = mistral_pack(model="mistral-large-latest")
    c = openai_compatible_pack(model="gpt-4o-mini")
    assert o.tool_dialect == "openai-tools"
    assert a.tool_dialect == "anthropic-tools"
    assert m.tool_dialect == "mistral-tools"
    assert c.tool_dialect == "openai-tools"
    assert "openai" in o.prompt_adaptation.lower()
    assert "anthropic" in a.prompt_adaptation.lower()
    assert "mistral" in m.prompt_adaptation.lower()
    assert m.data_residency == "eu"
    assert set(REQUIRED_LIVE_PROVIDERS) == {
        "openai",
        "anthropic",
        "mistral",
        "openai-compatible",
    }


def test_tool_dialect_auto_from_pack():
    tools = [("search.cited", "search", {"type": "object", "properties": {}})]
    openai_shaped = prepare_tools_for_pack(openai_pack(model="m"), tools)
    assert openai_shaped[0]["type"] == "function"
    anth = prepare_tools_for_pack(anthropic_pack(model="m"), tools)
    assert anth[0]["name"] == "search-cited"
    assert "input_schema" in anth[0]
    mistral_shaped = prepare_tools_for_pack(mistral_pack(model="m"), tools)
    assert mistral_shaped[0]["type"] == "function"


def test_openai_and_mistral_mock_http_use_dedicated_packs():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        assert "model" in body
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"role": "assistant", "content": "pong"}, "finish_reason": "stop"}
                ],
                "usage": {"total_tokens": 2},
            },
        )

    client = _mock_client(handler)
    for pack, name in (
        (openai_pack(model="gpt-4o"), "openai"),
        (mistral_pack(model="mistral-large-latest"), "mistral"),
        (openai_compatible_pack(model="x"), "openai-compatible"),
    ):
        provider = OpenAICompatibleProvider(
            pack=pack,
            base_url="https://example.test/v1",
            api_key="test-key",
            client=client,
        )
        assert provider.pack.provider == name
        result = provider.complete(
            CompletionRequest(messages=[{"role": "user", "content": "hi"}], max_tokens=8)
        )
        assert result.text == "pong"


def test_anthropic_mock_http_accepts_anthropic_tools():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        assert body["model"] == "claude-sonnet-4-5"
        assert body["tools"][0]["name"] == "search.cited"
        assert "input_schema" in body["tools"][0]
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    pack = anthropic_pack(model="claude-sonnet-4-5")
    tools = prepare_tools_for_pack(
        pack, [("search.cited", "search", {"type": "object", "properties": {}})]
    )
    provider = AnthropicProvider(
        pack=pack,
        api_key="test-key",
        base_url="https://example.test",
        client=_mock_client(handler),
    )
    result = provider.complete(
        CompletionRequest(
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=32,
            tools=tools,
        )
    )
    assert result.text == "ok"


def test_selecting_provider_auto_applies_pack(monkeypatch):
    gateway = ProviderGateway(register_http=False)
    # Register adapted OpenAI pack without real network.
    gateway.register(
        OpenAICompatibleProvider(
            pack=openai_pack(model="gpt-4o"),
            base_url="https://example.test/v1",
            api_key="k",
            client=_mock_client(
                lambda r: httpx.Response(
                    200,
                    content=(
                        'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
                        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
                        "data: [DONE]\n\n"
                    ),
                )
            ),
        )
    )
    svc = ConversationService(gateway=gateway)
    profile, _ = svc.bootstrap_profile(email="p@ex.com", display_name="P")
    conv = svc.create_conversation(profile_id=profile.id, title="")
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="bonjour",
        provider="openai",
    )
    # Pack is auto-applied at selection (send_message), before stream.
    journal = list(svc.orchestrator.journal.list_events(run.id))
    pack_evt = next(e for e in journal if e.event_type == "run.pack_applied")
    assert pack_evt.payload["provider"] == "openai"
    assert pack_evt.payload["tool_dialect"] == "openai-tools"
    assert pack_evt.payload["auto"] is True
    working = svc.orchestrator.working_memory(run.id)
    assert working["active_pack"]["tool_dialect"] == "openai-tools"
    assert run.provider == "openai"
    list(svc.stream_run(run.id))
    assert svc.orchestrator.get(run.id).state is RunState.COMPLETE


def test_production_require_clear_errors(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_COMPAT_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_COMPAT_API_KEY", raising=False)
    monkeypatch.delenv("DM_STRICT_LIVE_PROVIDERS", raising=False)
    st = status_for("openai", registered=False)
    assert not st.ready
    assert st.required is False  # Lot 2: optional
    assert "OPENAI_API_KEY" in st.message
    # Default: never blocks startup.
    require_production_ready(registered=set())
    monkeypatch.setenv("DM_STRICT_LIVE_PROVIDERS", "1")
    with pytest.raises(RuntimeError, match="connexions live manquantes"):
        require_production_ready(registered=set())
