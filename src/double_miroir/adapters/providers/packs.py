"""Canonical capability packs for optional live providers.

Selecting a provider in UI/config binds this pack automatically on the single
ReAct harness path (prompt adaptation + tool dialect + capabilities) — no
manual pack step. No provider is mandatory at startup (Lot 2).

``max_output_tokens`` is calibrated per documented / probed model capacity
(Partie II §9.4): models that accept 32768+ advertise it; smaller models keep
their real limit.
"""

from __future__ import annotations

from double_miroir.adapters.providers.base import CompatibilityPack, ProviderCapabilities
from double_miroir.app.tools.execution_allowlist import CHAT_SUPPORTED_TOOLS

# Catalog of common live providers (bootstrap / docs). None are mandatory.
REQUIRED_LIVE_PROVIDERS: tuple[str, ...] = (
    "openai",
    "anthropic",
    "mistral",
    "openai-compatible",
)
# Alias — Lot 2 naming.
OPTIONAL_LIVE_PROVIDERS = REQUIRED_LIVE_PROVIDERS

# Env vars required for a production setup of each provider (names only).
REQUIRED_ENV: dict[str, tuple[str, ...]] = {
    "openai": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "mistral": ("MISTRAL_API_KEY",),
    "openai-compatible": ("OPENAI_COMPAT_BASE_URL", "OPENAI_COMPAT_API_KEY"),
}


def calibrate_max_output(*, provider: str, model: str) -> int:
    """Documented / conservative output ceiling for the model family."""
    p = (provider or "").strip().lower()
    m = (model or "").strip().lower()

    if p in {"openai", "azure-openai", "azure_openai"}:
        if any(tok in m for tok in ("o1", "o3", "o4", "gpt-5", "gpt-4.1")):
            return 32_768
        if "gpt-4o" in m or "gpt-4-turbo" in m:
            return 16_384
        if "gpt-3.5" in m:
            return 4_096
        return 16_384

    if p == "anthropic":
        if any(tok in m for tok in ("claude-sonnet-4", "claude-opus-4", "claude-4", "claude-3-7")):
            return 32_768
        if "haiku" in m:
            return 8_192
        if "claude-3-5" in m or "claude-3-opus" in m:
            return 8_192
        return 16_384

    if p in {"gemini", "google"}:
        if any(tok in m for tok in ("gemini-2.5", "gemini-3", "pro", "flash")):
            return 32_768
        return 8_192

    if p == "mistral":
        if "large" in m or "pixtral" in m:
            return 32_768
        if "small" in m or "ministral" in m:
            return 8_192
        return 16_384

    if p == "ollama":
        # Local models vary; keep a real local ceiling, not a cloud fantasy.
        return 8_192

    # Generic OpenAI-compatible — conservative default; probe may raise later.
    if any(tok in m for tok in ("32768", "32k", "65k", "65536", "100k")):
        return 32_768
    return 16_384


def _openai_reasoning_capable(model: str) -> bool:
    m = (model or "").strip().lower()
    return any(tok in m for tok in ("o1", "o3", "o4", "gpt-5", "gpt-6", "gpt-4.1", "reasoning"))


def _openai_reservation_rate(model: str) -> float:
    from double_miroir.adapters.providers.tariffs import openai_rates
    rates = openai_rates(model)
    # Legacy admission fallback is a reservation, not an actual cost estimate.
    return max(rates) / 1000 if rates else 0.005


def openai_pack(*, model: str) -> CompatibilityPack:
    reasoning = _openai_reasoning_capable(model)
    return CompatibilityPack(
        provider="openai",
        model=model,
        capabilities=ProviderCapabilities(
            streaming=True,
            tools=True,
            structured_json=True,
            vision=True,
            context_tokens=128_000,
            max_output_tokens=calibrate_max_output(provider="openai", model=model),
            cache_prefix=False,
            cited_search=False,
            code_exec=False,
            supports_temperature=not reasoning,
            supports_stream_options=True,
            supports_reasoning_effort=reasoning,
            supports_thinking=False,
            supports_parallel_tool_calls=True,
            max_tokens_field="max_completion_tokens" if reasoning else "max_tokens",
        ),
        prompt_adaptation=(
            f"PROVIDER ADAPTATION openai/{model}\n"
            "- Dialect: OpenAI Chat Completions + native function/tool calling.\n"
            "- Prefer tool calls for verifiable, time-sensitive, or file-bound facts.\n"
            "- Use the explicitly requested output format; never invent tool results.\n"
            "- Parallel tool calls allowed when independent."
        ),
        cost_per_1k_tokens_usd=_openai_reservation_rate(model),
        quality_score=0.9,
        risk_score=0.35,
        data_residency="us",
        tool_dialect="openai-tools",
        supported_tools=CHAT_SUPPORTED_TOOLS,
        error_rate=0.02,
        available=True,
    )


def anthropic_pack(*, model: str) -> CompatibilityPack:
    thinking = any(
        tok in (model or "").lower()
        for tok in (
            "claude-3-7",
            "claude-4",
            "claude-sonnet-4",
            "claude-opus-4",
            "claude-haiku-4",
            "thinking",
        )
    )
    return CompatibilityPack(
        provider="anthropic",
        model=model,
        capabilities=ProviderCapabilities(
            streaming=True,
            tools=True,
            structured_json=True,
            vision=True,
            context_tokens=200_000,
            max_output_tokens=calibrate_max_output(provider="anthropic", model=model),
            cache_prefix=True,
            cited_search=False,
            code_exec=False,
            supports_temperature=not thinking,
            supports_stream_options=False,
            supports_reasoning_effort=False,
            supports_thinking=thinking,
            supports_parallel_tool_calls=False,
            max_tokens_field="max_tokens",
        ),
        prompt_adaptation=(
            f"PROVIDER ADAPTATION anthropic/{model}\n"
            "- Dialect: Anthropic Messages API with tool_use / tool_result blocks.\n"
            "- System content is a top-level field; keep policy layers in system.\n"
            "- Use tools for verifiable facts; never fabricate tool_use results.\n"
            "- Prefer concise, evidence-aware answers; mark uncertainty."
        ),
        cost_per_1k_tokens_usd=0.006,
        quality_score=0.92,
        risk_score=0.3,
        data_residency="us",
        tool_dialect="anthropic-tools",
        supported_tools=CHAT_SUPPORTED_TOOLS,
        error_rate=0.02,
        available=True,
    )


def mistral_pack(*, model: str) -> CompatibilityPack:
    return CompatibilityPack(
        provider="mistral",
        model=model,
        capabilities=ProviderCapabilities(
            streaming=True,
            tools=True,
            structured_json=True,
            vision=False,
            context_tokens=128_000,
            max_output_tokens=calibrate_max_output(provider="mistral", model=model),
            cache_prefix=False,
            cited_search=False,
            code_exec=False,
            supports_temperature=True,
            supports_stream_options=False,
            supports_reasoning_effort=False,
            supports_thinking=False,
            supports_parallel_tool_calls=True,
            max_tokens_field="max_tokens",
        ),
        prompt_adaptation=(
            f"PROVIDER ADAPTATION mistral/{model}\n"
            "- Dialect: Mistral Chat Completions (OpenAI-shaped wire format).\n"
            "- Tool calling uses function tools; keep JSON args strict.\n"
            "- EU-friendly residency posture; concise factual answers.\n"
            "- Prefer tools for changing or document-bound facts."
        ),
        cost_per_1k_tokens_usd=0.003,
        quality_score=0.82,
        risk_score=0.35,
        data_residency="eu",
        tool_dialect="mistral-tools",
        supported_tools=CHAT_SUPPORTED_TOOLS,
        error_rate=0.025,
        available=True,
    )


def openai_compatible_pack(*, model: str, provider: str = "openai-compatible") -> CompatibilityPack:
    return CompatibilityPack(
        provider=provider,
        model=model,
        capabilities=ProviderCapabilities(
            streaming=True,
            tools=True,
            structured_json=True,
            vision=False,
            context_tokens=128_000,
            max_output_tokens=calibrate_max_output(provider=provider, model=model),
            cache_prefix=False,
            cited_search=False,
            code_exec=False,
            supports_temperature=True,
            # Many local / third-party endpoints reject stream_options.
            supports_stream_options=False,
            supports_reasoning_effort=_openai_reasoning_capable(model),
            supports_thinking=False,
            supports_parallel_tool_calls=True,
            max_tokens_field="max_tokens",
        ),
        prompt_adaptation=(
            f"PROVIDER ADAPTATION {provider}/{model}\n"
            "- Dialect: configurable OpenAI-compatible Chat Completions "
            "(base_url + api_key).\n"
            "- Assume function/tool calling when the endpoint advertises it.\n"
            "- Prefer tools for verifiable facts; never invent tool results.\n"
            "- Keep prompts portable across vendors on this wire format."
        ),
        cost_per_1k_tokens_usd=0.002,
        quality_score=0.75,
        risk_score=0.4,
        data_residency="any",
        tool_dialect="openai-tools",
        supported_tools=CHAT_SUPPORTED_TOOLS,
        error_rate=0.03,
        available=True,
    )


def ollama_pack(*, model: str) -> CompatibilityPack:
    """Adapted pack for local Ollama (not a thin generic openai-compat default).

    Selecting ``ollama`` auto-applies this pack on the single ReAct harness —
    same path as OpenAI / Anthropic / Mistral.
    """
    return CompatibilityPack(
        provider="ollama",
        model=model,
        capabilities=ProviderCapabilities(
            streaming=True,
            tools=True,
            structured_json=True,
            vision=False,
            context_tokens=32_768,
            max_output_tokens=calibrate_max_output(provider="ollama", model=model),
            cache_prefix=False,
            cited_search=False,
            code_exec=False,
            supports_temperature=True,
            supports_stream_options=False,
            supports_reasoning_effort=False,
            supports_thinking=False,
            supports_parallel_tool_calls=False,
            max_tokens_field="max_tokens",
        ),
        prompt_adaptation=(
            f"PROVIDER ADAPTATION ollama/{model}\n"
            "- Dialect: local Ollama via OpenAI-compatible /v1 Chat Completions.\n"
            "- Tool calling uses function tools when the model supports them; "
            "keep JSON arguments strict and minimal.\n"
            "- Local residency: never assume cloud-side tools or web browsing.\n"
            "- Prefer short, concrete answers; use tools for verifiable facts.\n"
            "- Suitable as frontier or aux (DM_AUX_PROVIDER=ollama) model."
        ),
        cost_per_1k_tokens_usd=0.0,
        quality_score=0.55,
        risk_score=0.2,
        data_residency="local",
        tool_dialect="ollama-tools",
        supported_tools=CHAT_SUPPORTED_TOOLS,
        error_rate=0.04,
        available=True,
        resume_strategy="portable_checkpoint",
    )


def gemini_pack(*, model: str) -> CompatibilityPack:
    thinking = any(
        tok in (model or "").lower()
        for tok in ("gemini-2.5", "gemini-3", "thinking")
    )
    return CompatibilityPack(
        provider="gemini",
        model=model,
        capabilities=ProviderCapabilities(
            streaming=True,
            tools=True,
            structured_json=True,
            vision=True,
            context_tokens=1_000_000,
            max_output_tokens=calibrate_max_output(provider="gemini", model=model),
            cache_prefix=False,
            cited_search=False,
            code_exec=False,
            supports_temperature=True,
            supports_stream_options=False,
            supports_reasoning_effort=False,
            supports_thinking=thinking,
            supports_parallel_tool_calls=False,
            max_tokens_field="maxOutputTokens",
        ),
        prompt_adaptation=(
            f"PROVIDER ADAPTATION gemini/{model}\n"
            "- Dialect: Google Gemini generateContent with functionDeclarations.\n"
            "- systemInstruction / contents / thoughtSignature when required.\n"
            "- Never surface thought parts as user-visible text.\n"
            "- Prefer tools for verifiable or document-bound facts."
        ),
        cost_per_1k_tokens_usd=0.0015,
        quality_score=0.86,
        risk_score=0.35,
        data_residency="us",
        tool_dialect="gemini-tools",
        supported_tools=CHAT_SUPPORTED_TOOLS,
        error_rate=0.02,
        available=True,
        resume_strategy="portable_checkpoint",
    )
