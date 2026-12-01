"""Generic OpenAI-compatible endpoint from env (base_url + api_key)."""

from __future__ import annotations

from double_miroir.adapters.providers.openai_compatible import (
    OpenAICompatibleProvider,
    from_env_openai_compatible,
)


def from_env() -> OpenAICompatibleProvider | None:
    return from_env_openai_compatible(
        provider="openai-compatible",
        base_url_env="OPENAI_COMPAT_BASE_URL",
        api_key_env="OPENAI_COMPAT_API_KEY",
        model_env="OPENAI_COMPAT_MODEL",
        default_model="gpt-4o-mini",
    )
