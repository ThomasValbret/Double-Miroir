"""Configurable OpenAI-compatible endpoint (base_url + api_key) — required live base."""

from __future__ import annotations

import os

from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.packs import openai_compatible_pack


def from_env() -> OpenAICompatibleProvider | None:
    base_url = (os.environ.get("OPENAI_COMPAT_BASE_URL") or "").strip()
    api_key = (os.environ.get("OPENAI_COMPAT_API_KEY") or "").strip()
    if not base_url or not api_key:
        return None
    model = (os.environ.get("OPENAI_COMPAT_MODEL") or "gpt-4o-mini").strip()
    return OpenAICompatibleProvider(
        pack=openai_compatible_pack(model=model),
        base_url=base_url,
        api_key=api_key,
    )
