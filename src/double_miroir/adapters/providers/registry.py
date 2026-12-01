"""Register HTTP providers from environment into a gateway."""

from __future__ import annotations

from typing import Callable

from double_miroir.adapters.providers.gateway import ProviderGateway


def _try_register(gateway: ProviderGateway, factory: Callable[[], object | None]) -> None:
    provider = factory()
    if provider is not None:
        gateway.register(provider)  # type: ignore[arg-type]


def register_http_providers(gateway: ProviderGateway) -> list[str]:
    """Load real HTTP adapters when credentials / base URLs are present.

    Mocks remain registered. Returns names of HTTP providers that were added.
    """
    from double_miroir.adapters.providers import (
        anthropic,
        azure_openai,
        cohere,
        deepseek,
        gemini,
        groq,
        mistral,
        ollama,
        openai,
        openai_compat_env,
    )

    before = {p.provider for p in gateway.list_packs()}
    for factory in (
        openai.from_env,
        anthropic.from_env,
        gemini.from_env,
        azure_openai.from_env,
        mistral.from_env,
        groq.from_env,
        deepseek.from_env,
        cohere.from_env,
        ollama.from_env,
        openai_compat_env.from_env,
    ):
        _try_register(gateway, factory)
    after = {p.provider for p in gateway.list_packs()}
    return sorted(after - before)
