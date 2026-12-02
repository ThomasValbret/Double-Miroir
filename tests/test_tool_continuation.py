"""Étape 3 tranche — continuation outils dialecte-correcte."""

from __future__ import annotations

from double_miroir.adapters.providers.base import CompatibilityPack, ProviderCapabilities, ToolCallDelta
from double_miroir.adapters.providers.packs import anthropic_pack, openai_pack
from double_miroir.adapters.providers.tool_dialect import continuation_after_tools


def test_openai_continuation_includes_assistant_tool_calls():
    calls = [
        ToolCallDelta(id="call_1", name="search.cited", arguments='{"query":"x"}')
    ]
    obs = [{"tool": "search.cited", "ok": True, "output": {"hits": []}, "untrusted": True}]
    msgs = continuation_after_tools(openai_pack(model="gpt-4o"), tool_calls=calls, observations=obs)
    assert msgs[0]["role"] == "assistant"
    assert msgs[0]["tool_calls"][0]["id"] == "call_1"
    assert msgs[0]["tool_calls"][0]["function"]["name"] == "search.cited"
    assert msgs[1]["role"] == "tool"
    assert msgs[1]["tool_call_id"] == "call_1"


def test_anthropic_continuation_tool_use_then_result():
    calls = [ToolCallDelta(id="tu_1", name="files.read", arguments='{"filename":"a.txt"}')]
    obs = [{"tool": "files.read", "ok": True, "output": {"text": "hi"}, "untrusted": True}]
    msgs = continuation_after_tools(
        anthropic_pack(model="claude-sonnet-4-5"), tool_calls=calls, observations=obs
    )
    assert msgs[0]["role"] == "assistant"
    assert msgs[0]["content"][0]["type"] == "tool_use"
    assert msgs[0]["content"][0]["id"] == "tu_1"
    assert msgs[1]["content"][0]["type"] == "tool_result"
    assert msgs[1]["content"][0]["tool_use_id"] == "tu_1"


def test_gemini_continuation_function_call_and_response():
    pack = CompatibilityPack(
        provider="gemini",
        model="gemini-2.0-flash",
        capabilities=ProviderCapabilities(tools=True, streaming=True, context_tokens=128000),
        prompt_adaptation="gemini",
        tool_dialect="gemini-tools",
        supported_tools=("search.cited", "files.read", "memory.recall"),
    )
    calls = [ToolCallDelta(id="search.cited", name="search.cited", arguments='{"query":"q"}')]
    obs = [{"tool": "search.cited", "ok": True, "output": {"hits": [1]}, "untrusted": True}]
    msgs = continuation_after_tools(pack, tool_calls=calls, observations=obs)
    assert msgs[0]["role"] == "model"
    assert "functionCall" in msgs[0]["parts"][0]
    assert msgs[1]["role"] == "user"
    assert "functionResponse" in msgs[1]["parts"][0]
    assert msgs[1]["parts"][0]["functionResponse"]["response"]["ok"] is True
