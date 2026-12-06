"""Lot 4 — effort mapping, Gemini dialect finishings, tool call-id loop."""

from __future__ import annotations

import json
from uuid import uuid4

import httpx

from double_miroir.adapters.providers.base import (
    CompatibilityPack,
    ProviderCapabilities,
    ToolCallDelta,
)
from double_miroir.adapters.providers.finish import normalize_finish_reason
from double_miroir.adapters.providers.gemini import GeminiProvider, _extract_parts
from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.packs import anthropic_pack, openai_pack
from double_miroir.adapters.providers.tool_dialect import continuation_after_tools
from double_miroir.app.attachments import AttachmentService
from double_miroir.app.effort import resolve_effort
from double_miroir.app.tools import build_read_tool_stack


def test_resolve_effort_openai_reasoning():
    r = resolve_effort("approfondi", provider="openai", model="o3-mini")
    assert r.requested == "approfondi"
    assert r.resolved == "approfondi"
    assert r.wire.get("reasoning_effort") == "high"
    assert r.supports_native is True


def test_resolve_effort_auto_keeps_model_and_picks_mid():
    r = resolve_effort("auto", provider="openai", model="o3-mini")
    assert r.resolved == "auto"
    assert r.wire.get("reasoning_effort") == "medium"
    assert r.model == "o3-mini"


def test_resolve_effort_gemini_thinking_config():
    # Live API rejects thinkingBudget=0 — Rapide omits thinkingConfig.
    r = resolve_effort("rapide", provider="gemini", model="gemini-2.5-flash")
    assert "thinkingConfig" not in r.wire
    assert r.display.get("gemini_mode") == "omit_thinking"
    deep = resolve_effort("approfondi", provider="gemini", model="gemini-2.5-pro")
    assert deep.wire["thinkingConfig"]["thinkingBudget"] == 8192


def test_resolve_effort_anthropic_budget():
    r = resolve_effort("approfondi", provider="anthropic", model="claude-sonnet-4-5")
    assert r.wire["thinking"]["budget_tokens"] == 16_000


def test_normalize_gemini_max_tokens_is_length():
    assert (
        normalize_finish_reason("MAX_TOKENS", provider="gemini") == "length"
    )
    assert normalize_finish_reason("STOP", provider="gemini") == "stop"
    assert normalize_finish_reason("SAFETY", provider="gemini") == "refusal"


def test_gemini_thought_parts_are_internal_not_visible():
    data = {
        "candidates": [
            {
                "finishReason": "MAX_TOKENS",
                "content": {
                    "parts": [
                        {"text": "secret plan", "thought": True},
                        {"text": "visible answer"},
                    ]
                },
            }
        ]
    }
    texts, thoughts, tools, fr = _extract_parts(data)
    assert texts == ["visible answer"]
    assert thoughts == ["secret plan"]
    assert tools == []
    assert fr == "MAX_TOKENS"


def test_gemini_stream_maps_thought_and_max_tokens(monkeypatch):
    payload = {
        "candidates": [
            {
                "finishReason": "MAX_TOKENS",
                "content": {
                    "parts": [
                        {"text": "think", "thought": True},
                        {"text": "hello"},
                    ]
                },
            }
        ],
        "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 2},
    }

    class _Resp:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_lines(self):
            yield f"data: {json.dumps(payload)}"

        def read(self):
            return b""

    class _Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def stream(self, *a, **k):
            return _Resp()

    monkeypatch.setattr(httpx, "Client", _Client)
    pack = CompatibilityPack(
        provider="gemini",
        model="gemini-2.5-flash",
        capabilities=ProviderCapabilities(streaming=True, tools=True, context_tokens=128000),
        prompt_adaptation="gemini",
        tool_dialect="gemini-tools",
    )
    prov = GeminiProvider(pack=pack, api_key="x")
    chunks = list(prov.stream([{"role": "user", "content": "hi"}]))
    internals = [c for c in chunks if c.internal]
    visibles = [c for c in chunks if not c.done and not c.internal]
    done = [c for c in chunks if c.done][0]
    assert any(c.text == "think" for c in internals)
    assert "".join(c.text for c in visibles) == "hello"
    assert done.finish_reason == "length"


def test_two_same_tool_calls_get_distinct_observations_openai():
    calls = [
        ToolCallDelta(id="call_a", name="search.cited", arguments='{"query":"a"}'),
        ToolCallDelta(id="call_b", name="search.cited", arguments='{"query":"b"}'),
    ]
    obs = [
        {"tool": "search.cited", "call_id": "call_a", "ok": True, "output": {"hits": [1]}},
        {"tool": "search.cited", "call_id": "call_b", "ok": True, "output": {"hits": [2]}},
    ]
    msgs = continuation_after_tools(
        openai_pack(model="gpt-4o"), tool_calls=calls, observations=obs
    )
    assert msgs[1]["tool_call_id"] == "call_a"
    assert msgs[2]["tool_call_id"] == "call_b"
    assert '"hits": [1]' in msgs[1]["content"] or '"hits":[1]' in msgs[1]["content"].replace(
        " ", ""
    )
    body_b = json.loads(msgs[2]["content"])
    assert body_b["output"]["hits"] == [2]


def test_two_same_tool_calls_anthropic_and_gemini():
    calls = [
        ToolCallDelta(id="tu_1", name="files.read", arguments='{"filename":"a.txt"}'),
        ToolCallDelta(id="tu_2", name="files.read", arguments='{"filename":"b.txt"}'),
    ]
    obs = [
        {"tool": "files.read", "call_id": "tu_1", "ok": True, "output": {"text": "A"}},
        {"tool": "files.read", "call_id": "tu_2", "ok": True, "output": {"text": "B"}},
    ]
    anth = continuation_after_tools(
        anthropic_pack(model="claude-sonnet-4-5"), tool_calls=calls, observations=obs
    )
    assert anth[1]["content"][0]["tool_use_id"] == "tu_1"
    assert "A" in anth[1]["content"][0]["content"]
    assert anth[2]["content"][0]["tool_use_id"] == "tu_2"
    assert "B" in anth[2]["content"][0]["content"]

    pack = CompatibilityPack(
        provider="gemini",
        model="gemini-2.0-flash",
        capabilities=ProviderCapabilities(tools=True, streaming=True, context_tokens=128000),
        prompt_adaptation="gemini",
        tool_dialect="gemini-tools",
        supported_tools=("search.cited", "files.read", "memory.recall"),
    )
    gem = continuation_after_tools(pack, tool_calls=calls, observations=obs)
    assert gem[1]["parts"][0]["functionResponse"]["response"]["output"]["text"] == "A"
    assert gem[1]["parts"][1]["functionResponse"]["response"]["output"]["text"] == "B"


def test_openai_stream_includes_reasoning_effort(monkeypatch):
    captured: dict = {}

    class _Resp:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":null}]}'
            yield (
                'data: {"choices":[{"delta":{},"finish_reason":"length"}],'
                '"usage":{"prompt_tokens":1,"completion_tokens":1}}\n'
            )
            yield "data: [DONE]"

        def read(self):
            return b""

    class _Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def close(self):
            return None

        def stream(self, method, url, headers=None, json=None):
            captured["body"] = json
            return _Resp()

    monkeypatch.setattr(httpx, "Client", _Client)
    pack = openai_pack(model="o3-mini")
    prov = OpenAICompatibleProvider(
        pack=pack, base_url="https://api.openai.com/v1", api_key="sk"
    )
    chunks = list(
        prov.stream(
            [{"role": "user", "content": "hi"}],
            options={"reasoning_effort": "high"},
        )
    )
    assert captured["body"]["reasoning_effort"] == "high"
    assert chunks[-1].finish_reason == "length"


def test_search_distinguishes_consulted_and_claims(monkeypatch):
    from double_miroir.app.research.web_public import PublicWebBackend
    from test_web_public_research import _mock_fetch
    monkeypatch.setattr("double_miroir.app.research.web_public.get_public_backend",
                        lambda: PublicWebBackend(fetch_fn=_mock_fetch, allow_network=False, stub_fallback=False))
    stack = build_read_tool_stack()
    out = stack.search.search("ReAct orchestrator", run_id=uuid4())
    assert out["hit_count"] >= 1
    assert len(out["consulted"]) == out["hit_count"]
    assert out["claims"] == []
    span_id = __import__("uuid").UUID(out["hits"][0]["span_id"])
    cite = stack.evidence.cite(span_id=span_id, claim="hash is recorded")
    assert cite.claim == "hash is recorded"


def test_files_read_via_attachment_seed():
    stack = build_read_tool_stack()
    atts = AttachmentService()
    profile = uuid4()
    rec = atts.upload(
        actor=profile,
        profile_id=profile,
        filename="brief.txt",
        content=b"piece jointe utile",
        content_type="text/plain",
    )
    _, blob = atts.download(rec.id, actor=profile)
    stack.files.put_fixture(rec.filename, blob, alias=str(rec.id))
    by_name = stack.files.read(rec.filename, profile_id=profile)
    by_id = stack.files.read(attachment_id=str(rec.id), profile_id=profile)
    assert by_name["ok"] is True
    assert "piece jointe" in by_name["excerpt"]
    assert by_id["ok"] is True
    assert "piece jointe" in by_id["excerpt"]
