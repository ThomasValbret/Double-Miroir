"""Ollama local adapter (OpenAI-compatible /v1 endpoint)."""

from __future__ import annotations

import os

from double_miroir.adapters.providers.openai_compatible import (
    OpenAICompatibleProvider,
    default_openai_compat_pack,
)


def from_env() -> OpenAICompatibleProvider | None:
    """Register when OLLAMA_BASE_URL is set (default http://127.0.0.1:11434/v1).

    Ollama is opt-in via OLLAMA_ENABLED=1 or an explicit non-empty OLLAMA_BASE_URL
    override; otherwise CI stays mock-only.
    """
    enabled = (os.environ.get("OLLAMA_ENABLED") or "").strip().lower() in {"1", "true", "yes"}
    base_url = (os.environ.get("OLLAMA_BASE_URL") or "").strip()
    if not enabled and not base_url:
        return None
    if not base_url:
        base_url = "http://127.0.0.1:11434/v1"
    model = (os.environ.get("OLLAMA_MODEL") or "llama3.2").strip()
    api_key = (os.environ.get("OLLAMA_API_KEY") or "ollama").strip()
    pack = default_openai_compat_pack(
        provider="ollama",
        model=model,
        prompt_adaptation=(
            f"PROVIDER ADAPTATION ollama/{model}\n"
            "- Local OpenAI-compatible Ollama endpoint.\n"
            "- Suitable as configurable small/aux model."
        ),
        cost_per_1k_tokens_usd=0.0,
        quality_score=0.55,
        risk_score=0.2,
        data_residency="local",
        context_tokens=32_768,
    )
    return OpenAICompatibleProvider(pack=pack, base_url=base_url, api_key=api_key)
