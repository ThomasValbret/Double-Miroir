"""Partie II §9 — prompts catalog + adapter wire matrix (local endpoints)."""

from __future__ import annotations

import json

import httpx
import pytest

from double_miroir.adapters.providers.anthropic import AnthropicProvider
from double_miroir.adapters.providers.base import CompletionRequest
from double_miroir.adapters.providers.gemini import GeminiProvider
from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.packs import (
    anthropic_pack,
    calibrate_max_output,
    gemini_pack,
    mistral_pack,
    ollama_pack,
    openai_compatible_pack,
    openai_pack,
)
from double_miroir.adapters.providers.wire_options import (
    UnsupportedOptionError,
    filter_request_options,
)
from double_miroir.app.conversation.inference import ChatInferenceConfig, InferenceParams
from double_miroir.app.conversation.intake import (
    IntentRoute,
    _heuristic_intent,
    _sanitize_intent_from_message,
    classify_intent,
)
from double_miroir.app.conversation.system_prompt import build_system_skeleton
from double_miroir.app.prompt.catalog import (
    CATALOG,
    CLASSIFY_V1,
    COMPACTION_V1,
    REWRITE_V1,
    SUGGESTIONS_V1,
    SYSTEM_MAIN_V1,
    TITLE_V1,
    TOOL_LOOP_V1,
)
from double_miroir.app.prompt.compiler import PLATFORM_POLICY_V1
from double_miroir.app.prompt.structured import parse_structured_json


def _mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0)


def test_system_main_contract_versioned_no_double_personality():
    assert SYSTEM_MAIN_V1.version.startswith("9.1")
    body = SYSTEM_MAIN_V1.content
    assert "jugement indépendant" in body.lower() or "jugement indépendant" in body
    assert "permissions viennent de l’hôte" in body or "permissions viennent de l'hôte" in body
    assert "fait établi" in body
    assert "préférence" in body
    # Compiler points to catalog once — no second judgment block.
    assert SYSTEM_MAIN_V1.id in PLATFORM_POLICY_V1
    assert "do not restate a second personality" in PLATFORM_POLICY_V1
    skeleton = build_system_skeleton(
        ChatInferenceConfig(),
        announced_tools=["search.cited"],
    )
    assert SYSTEM_MAIN_V1.fingerprint in skeleton
    assert TOOL_LOOP_V1.fingerprint in skeleton
    assert skeleton.count("Tu es Double-Miroir") == 1


def test_intake_rewrite_catalog_and_negation():
    assert CLASSIFY_V1.version.startswith("9.2")
    assert REWRITE_V1.version.startswith("9.3")
    assert "Explique" not in CLASSIFY_V1.content or "explication" in CLASSIFY_V1.content.lower()
    intent = _heuristic_intent("Explique ce code sans le lancer")
    assert intent.effect == "negated"
    assert intent.code is False
    assert intent.goal == "answer"
    # Model JSON claiming execute is still host-sanitized.
    dirty = IntentRoute(code=True, goal="execute", effect="explicit")
    clean = _sanitize_intent_from_message("Explique ce code sans le lancer", dirty)
    assert clean.code is False
    assert clean.effect == "negated"


def test_compaction_title_suggestions_fragments():
    assert "checkpoint" in COMPACTION_V1.content.lower() or "suffixe" in COMPACTION_V1.content
    assert "ligne descriptive" in TITLE_V1.content.lower()
    assert "liste JSON" in SUGGESTIONS_V1.content or "[]" in SUGGESTIONS_V1.content
    assert "statut du processus" in TOOL_LOOP_V1.content.lower() or "reçu" in TOOL_LOOP_V1.content


def test_invalid_json_bounded_fallback_no_tool_write():
    bad = parse_structured_json("not-json {{{", kind="object")
    assert bad.ok is False
    assert bad.reason == "invalid_json"
    assert bad.data == {}

    class _BadProvider:
        pack = openai_pack(model="gpt-4o")

        def complete(self, request: CompletionRequest):
            from double_miroir.adapters.providers.base import CompletionResult

            return CompletionResult(text="<<<pas un json>>>", finish_reason="stop")

    route = classify_intent(
        _BadProvider(),  # type: ignore[arg-type]
        message="bonjour",
        history=[],
        params=InferenceParams(temperature=0.0, max_tokens=64),
    )
    assert "invalid_json_fallback" in route.reason
    assert route.code is False
    assert "code.exec" not in route.tool_names()


def test_calibrated_max_output_tokens():
    assert calibrate_max_output(provider="openai", model="gpt-4.1") >= 32_768
    assert openai_pack(model="gpt-4.1").capabilities.max_output_tokens >= 32_768
    assert openai_pack(model="gpt-4o").capabilities.max_output_tokens == 16_384
    assert anthropic_pack(model="claude-sonnet-4-5").capabilities.max_output_tokens >= 32_768
    assert gemini_pack(model="gemini-2.5-flash").capabilities.max_output_tokens >= 32_768
    assert mistral_pack(model="mistral-large-latest").capabilities.max_output_tokens >= 32_768
    assert ollama_pack(model="llama3.2").capabilities.max_output_tokens == 8_192
    assert ollama_pack(model="llama3.2").capabilities.supports_stream_options is False
    assert openai_compatible_pack(model="local-32k").capabilities.max_output_tokens >= 32_768


def test_unsupported_options_refused():
    pack = ollama_pack(model="llama3.2")
    with pytest.raises(UnsupportedOptionError) as exc:
        filter_request_options(pack, {"reasoning_effort": "high"})
    assert exc.value.code == "unsupported_option"
    # Soft hints still pass.
    soft = filter_request_options(pack, {"temperature_hint": 0.2})
    assert soft["temperature_hint"] == 0.2


def test_adapter_matrix_local_endpoints_capture_bodies():
    captured: dict[str, dict] = {}

    def openai_handler(request: httpx.Request) -> httpx.Response:
        captured["openai"] = json.loads(request.content.decode())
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

    def anth_handler(request: httpx.Request) -> httpx.Response:
        captured["anthropic"] = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    def gem_handler(request: httpx.Request) -> httpx.Response:
        captured["gemini"] = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"parts": [{"text": "ok"}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {"totalTokenCount": 2},
            },
        )

    # OpenAI — stream_options allowed; max_tokens field.
    oa = OpenAICompatibleProvider(
        pack=openai_pack(model="gpt-4o"),
        base_url="http://127.0.0.1:9/v1",
        api_key="k",
        client=_mock_client(openai_handler),
    )
    # Use complete (non-stream) — no stream_options.
    oa.complete(CompletionRequest(messages=[{"role": "user", "content": "hi"}], max_tokens=32))
    assert captured["openai"]["max_tokens"] == 32
    assert "stream_options" not in captured["openai"]
    assert "temperature" in captured["openai"]

    # Ollama / compat — no stream_options even on stream path body build.
    ol_bodies: list[dict] = []

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        ol_bodies.append(json.loads(request.content.decode()))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "local"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    ol = OpenAICompatibleProvider(
        pack=ollama_pack(model="llama3.2"),
        base_url="http://127.0.0.1:11434/v1",
        api_key="ollama",
        client=_mock_client(ollama_handler),
    )
    # stream() builds body with stream=True
    chunks = list(
        ol.stream(
            [{"role": "user", "content": "hi"}],
            max_tokens=16,
            options={"reasoning_effort": "high"} if False else None,
        )
    )
    del chunks
    assert ol_bodies
    assert "stream_options" not in ol_bodies[0]
    assert ol_bodies[0]["max_tokens"] == 16

    # Mistral — same OpenAI-shaped wire, no stream_options.
    mi_bodies: list[dict] = []

    def mist_handler(request: httpx.Request) -> httpx.Response:
        mi_bodies.append(json.loads(request.content.decode()))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "eu"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    mi = OpenAICompatibleProvider(
        pack=mistral_pack(model="mistral-large-latest"),
        base_url="http://127.0.0.1:9/v1",
        api_key="k",
        client=_mock_client(mist_handler),
    )
    list(mi.stream([{"role": "user", "content": "hi"}], max_tokens=8))
    assert "stream_options" not in mi_bodies[0]

    # Anthropic — system + max_tokens.
    anth = AnthropicProvider(
        pack=anthropic_pack(model="claude-sonnet-4-5"),
        api_key="k",
        base_url="http://127.0.0.1:9",
        client=_mock_client(anth_handler),
    )
    anth.complete(
        CompletionRequest(
            messages=[
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "hi"},
            ],
            max_tokens=64,
        )
    )
    assert captured["anthropic"]["max_tokens"] == 64
    assert captured["anthropic"]["system"]
    assert "stream_options" not in captured["anthropic"]

    # Gemini — systemInstruction + maxOutputTokens (local body contract).
    gem = GeminiProvider(
        pack=gemini_pack(model="gemini-2.5-flash"),
        api_key="k",
        base_url="http://127.0.0.1:9/v1beta",
    )
    body = gem._body(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        temperature=0.2,
        max_tokens=128,
        tools=None,
        options=None,
    )
    assert body["systemInstruction"]["parts"]
    assert body["generationConfig"]["maxOutputTokens"] == 128
    captured["gemini"] = body


def test_ollama_refuses_reasoning_effort_on_complete():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "x"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    ol = OpenAICompatibleProvider(
        pack=ollama_pack(model="llama3.2"),
        base_url="http://127.0.0.1:11434/v1",
        api_key="ollama",
        client=_mock_client(handler),
    )
    with pytest.raises(UnsupportedOptionError):
        ol.complete(
            CompletionRequest(
                messages=[{"role": "user", "content": "hi"}],
                max_tokens=8,
                options={"reasoning_effort": "high"},
            )
        )


def test_catalog_fingerprints_unique():
    fps = {t.fingerprint for t in CATALOG.values()}
    assert len(fps) == len(CATALOG)
