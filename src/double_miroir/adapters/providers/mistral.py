"""Mistral AI adapter (OpenAI-compatible API)."""

from __future__ import annotations

import os

from double_miroir.adapters.providers.openai_compatible import (
    OpenAICompatibleProvider,
    default_openai_compat_pack,
)


def from_env() -> OpenAICompatibleProvider | None:
    api_key = (os.environ.get("MISTRAL_API_KEY") or "").strip()
    if not api_key:
        return None
    model = (os.environ.get("MISTRAL_MODEL") or "mistral-large-latest").strip()
    base_url = (os.environ.get("MISTRAL_BASE_URL") or "https://api.mistral.ai/v1").strip()
    pack = default_openai_compat_pack(
        provider="mistral",
        model=model,
        prompt_adaptation=f"PROVIDER ADAPTATION mistral/{model}\n- Mistral Chat Completions dialect.",
        cost_per_1k_tokens_usd=0.003,
        quality_score=0.82,
        risk_score=0.35,
        data_residency="eu",
    )
    return OpenAICompatibleProvider(pack=pack, base_url=base_url, api_key=api_key)
