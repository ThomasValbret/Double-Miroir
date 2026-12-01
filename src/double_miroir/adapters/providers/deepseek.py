"""DeepSeek adapter (OpenAI-compatible API)."""

from __future__ import annotations

import os

from double_miroir.adapters.providers.openai_compatible import (
    OpenAICompatibleProvider,
    default_openai_compat_pack,
)


def from_env() -> OpenAICompatibleProvider | None:
    api_key = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
    if not api_key:
        return None
    model = (os.environ.get("DEEPSEEK_MODEL") or "deepseek-chat").strip()
    base_url = (os.environ.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").strip()
    pack = default_openai_compat_pack(
        provider="deepseek",
        model=model,
        prompt_adaptation=f"PROVIDER ADAPTATION deepseek/{model}\n- DeepSeek OpenAI-compatible dialect.",
        cost_per_1k_tokens_usd=0.001,
        quality_score=0.8,
        risk_score=0.4,
        data_residency="cn",
    )
    return OpenAICompatibleProvider(pack=pack, base_url=base_url, api_key=api_key)
