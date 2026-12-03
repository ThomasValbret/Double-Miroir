"""Canonical capability packs for optional live providers.

Selecting a provider in UI/config binds this pack automatically on the single
ReAct harness path (prompt adaptation + tool dialect + capabilities) — no
manual pack step. No provider is mandatory at startup (Lot 2).
"""

from __future__ import annotations

from double_miroir.adapters.providers.base import CompatibilityPack, ProviderCapabilities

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


def openai_pack(*, model: str) -> CompatibilityPack:
    return CompatibilityPack(
        provider="openai",
        model=model,
        capabilities=ProviderCapabilities(
            streaming=True,
            tools=True,
            structured_json=True,
            vision=True,
            context_tokens=128_000,
            max_output_tokens=16_384,
            cache_prefix=False,
            cited_search=False,
            code_exec=False,
        ),
        prompt_adaptation=(
            f"PROVIDER ADAPTATION openai/{model}\n"
            "- Dialect: OpenAI Chat Completions + native function/tool calling.\n"
            "- Prefer tool calls for verifiable, time-sensitive, or file-bound facts.\n"
            "- Markdown answers; never invent tool results.\n"
            "- Parallel tool calls allowed when independent."
        ),
        cost_per_1k_tokens_usd=0.005,
        quality_score=0.9,
        risk_score=0.35,
        data_residency="us",
        tool_dialect="openai-tools",
        supported_tools=("search.cited", "files.read", "code.exec", "memory.recall"),
        error_rate=0.02,
        available=True,
    )


def anthropic_pack(*, model: str) -> CompatibilityPack:
    return CompatibilityPack(
        provider="anthropic",
        model=model,
        capabilities=ProviderCapabilities(
            streaming=True,
            tools=True,
            structured_json=True,
            vision=True,
            context_tokens=200_000,
            max_output_tokens=16_384,
            cache_prefix=True,
            cited_search=False,
            code_exec=False,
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
        supported_tools=("search.cited", "files.read", "code.exec", "memory.recall"),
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
            max_output_tokens=16_384,
            cache_prefix=False,
            cited_search=False,
            code_exec=False,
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
        supported_tools=("search.cited", "files.read", "code.exec", "memory.recall"),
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
            max_output_tokens=16_384,
            cache_prefix=False,
            cited_search=False,
            code_exec=False,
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
        supported_tools=("search.cited", "files.read", "code.exec", "memory.recall"),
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
            cache_prefix=False,
            cited_search=False,
            code_exec=False,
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
        supported_tools=("search.cited", "files.read", "code.exec", "memory.recall"),
        error_rate=0.04,
        available=True,
        resume_strategy="portable_checkpoint",
    )
