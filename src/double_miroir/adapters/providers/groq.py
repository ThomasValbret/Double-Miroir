"""Groq adapter (OpenAI-compatible API)."""

from __future__ import annotations

import os

from double_miroir.adapters.providers.openai_compatible import (
    OpenAICompatibleProvider,
    default_openai_compat_pack,
)


def from_env() -> OpenAICompatibleProvider | None:
    api_key = (os.environ.get("GROQ_API_KEY") or "").strip()
    if not api_key:
        return None
    model = (os.environ.get("GROQ_MODEL") or "llama-3.3-70b-versatile").strip()
    base_url = (os.environ.get("GROQ_BASE_URL") or "https://api.groq.com/openai/v1").strip()
    pack = default_openai_compat_pack(
        provider="groq",
        model=model,
        prompt_adaptation=f"PROVIDER ADAPTATION groq/{model}\n- Groq OpenAI-compatible dialect.",
        cost_per_1k_tokens_usd=0.0008,
        quality_score=0.78,
        risk_score=0.4,
        data_residency="us",
    )
    return OpenAICompatibleProvider(pack=pack, base_url=base_url, api_key=api_key)
