"""Register HTTP providers from environment into a gateway."""

from __future__ import annotations

from typing import Callable

from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.packs import REQUIRED_LIVE_PROVIDERS
from double_miroir.adapters.providers.required import (
    production_mode_enabled,
    require_production_ready,
    required_statuses,
)


def _try_register(gateway: ProviderGateway, factory: Callable[[], object | None]) -> None:
    provider = factory()
    if provider is not None:
        gateway.register(provider)  # type: ignore[arg-type]


def register_http_providers(gateway: ProviderGateway) -> list[str]:
    """Load real HTTP adapters when credentials / base URLs are present.

    Mocks remain registered. Returns names of HTTP providers that were added.
    In production mode (DM_PRODUCTION / DM_REQUIRE_LIVE_PROVIDERS), raises if
    any of the four required live providers is missing.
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
    added = sorted(after - before)

    if production_mode_enabled():
        require_production_ready(registered=after)

    return added


def required_provider_report(gateway: ProviderGateway) -> list[dict]:
    """UI/API snapshot for the four obligatory live providers."""
    registered = {p.provider for p in gateway.list_packs()}
    rows = []
    for status in required_statuses(registered=registered):
        pack = None
        if status.registered:
            try:
                pack = gateway.get(status.provider).pack
            except Exception:  # noqa: BLE001
                pack = None
        rows.append(
            {
                "provider": status.provider,
                "required": status.required,
                "registered": status.registered,
                "ready": status.ready,
                "env_vars": list(status.env_vars),
                "missing_env": list(status.missing_env),
                "message": status.message,
                "model": pack.model if pack else None,
                "tool_dialect": pack.tool_dialect if pack else None,
                "capabilities": (
                    {
                        "streaming": pack.capabilities.streaming,
                        "tools": pack.capabilities.tools,
                        "structured_json": pack.capabilities.structured_json,
                        "vision": pack.capabilities.vision,
                        "context_tokens": pack.capabilities.context_tokens,
                    }
                    if pack
                    else None
                ),
                "prompt_adaptation_preview": (
                    (pack.prompt_adaptation[:180] + "…")
                    if pack and len(pack.prompt_adaptation) > 180
                    else (pack.prompt_adaptation if pack else None)
                ),
                "auto_pack": True,
            }
        )
    return rows


__all__ = [
    "REQUIRED_LIVE_PROVIDERS",
    "register_http_providers",
    "required_provider_report",
]
