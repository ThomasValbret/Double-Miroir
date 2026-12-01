"""OpenAI Chat Completions adapter (api.openai.com)."""

from __future__ import annotations

import os

from double_miroir.adapters.providers.openai_compatible import (
    OpenAICompatibleProvider,
    default_openai_compat_pack,
)


def from_env() -> OpenAICompatibleProvider | None:
    api_key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    if not api_key:
        return None
    model = (os.environ.get("OPENAI_MODEL") or "gpt-4o").strip()
    base_url = (os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").strip()
    pack = default_openai_compat_pack(
        provider="openai",
        model=model,
        prompt_adaptation=(
            f"PROVIDER ADAPTATION openai/{model}\n"
            "- Use OpenAI tool calling when facts are verifiable or time-sensitive.\n"
            "- Markdown answers; no fake tool results."
        ),
        cost_per_1k_tokens_usd=0.005,
        quality_score=0.9,
        risk_score=0.35,
        data_residency="us",
        context_tokens=128_000,
    )
    return OpenAICompatibleProvider(pack=pack, base_url=base_url, api_key=api_key)
