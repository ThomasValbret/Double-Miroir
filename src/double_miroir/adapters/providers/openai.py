"""OpenAI Chat Completions adapter — dedicated pack (prompt + openai-tools)."""

from __future__ import annotations

import os

from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.packs import openai_pack


def from_env() -> OpenAICompatibleProvider | None:
    api_key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    if not api_key:
        return None
    model = (os.environ.get("OPENAI_MODEL") or "gpt-4o").strip()
    base_url = (os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").strip()
    return OpenAICompatibleProvider(
        pack=openai_pack(model=model),
        base_url=base_url,
        api_key=api_key,
    )
