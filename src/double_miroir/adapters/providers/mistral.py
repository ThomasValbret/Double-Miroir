"""Mistral AI adapter — dedicated pack (prompt + mistral-tools dialect).

Wire format is OpenAI-shaped; the pack (not a generic compat default) carries
Mistral-specific prompt adaptation, EU residency, and tool dialect.
"""

from __future__ import annotations

import os

from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.packs import mistral_pack


def from_env() -> OpenAICompatibleProvider | None:
    api_key = (os.environ.get("MISTRAL_API_KEY") or "").strip()
    if not api_key:
        return None
    model = (os.environ.get("MISTRAL_MODEL") or "mistral-large-latest").strip()
    base_url = (os.environ.get("MISTRAL_BASE_URL") or "https://api.mistral.ai/v1").strip()
    return OpenAICompatibleProvider(
        pack=mistral_pack(model=model),
        base_url=base_url,
        api_key=api_key,
    )
