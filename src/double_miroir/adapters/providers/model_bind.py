"""Bind an explicit wire model onto a provider pack (connection ≠ model)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from double_miroir.adapters.providers.base import CompatibilityPack, Provider
from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider


def pack_with_model(pack: CompatibilityPack, model: str) -> CompatibilityPack:
    model = (model or "").strip() or pack.model
    if model == pack.model:
        return pack
    # Refresh adaptation line if it embeds the old model id.
    adaptation = pack.prompt_adaptation
    if pack.model and pack.model in adaptation:
        adaptation = adaptation.replace(pack.model, model)
    return replace(pack, model=model, prompt_adaptation=adaptation)


def bind_provider_model(provider: Provider, model: str) -> Provider:
    """Return a provider whose pack.model is the requested wire id."""
    model = (model or "").strip()
    if not model or model == provider.pack.model:
        return provider
    new_pack = pack_with_model(provider.pack, model)
    if isinstance(provider, OpenAICompatibleProvider):
        # A model switch on the same connection must refresh model-specific
        # wire capabilities and price reservations, not just its display name.
        if provider.pack.provider == "openai":
            from double_miroir.adapters.providers.packs import openai_pack
            new_pack = openai_pack(model=model)
        elif provider.pack.provider == "ollama-cloud":
            from double_miroir.adapters.providers.ollama_cloud import cloud_pack
            new_pack = cloud_pack(model)
        elif provider.pack.provider == "allmodels":
            from double_miroir.adapters.providers.allmodels import allmodels_pack
            new_pack = allmodels_pack(model)
        return OpenAICompatibleProvider(
            pack=new_pack,
            base_url=provider.base_url,
            api_key=provider.api_key,
            api_key_header=provider.api_key_header,
            api_key_prefix=provider.api_key_prefix,
            timeout=provider.timeout,
            default_temperature=provider.default_temperature,
            extra_headers=dict(provider.extra_headers),
            client=provider._client,
        )
    # Generic wrapper for mocks / anthropic / gemini: override pack property.
    return _PackOverride(provider, new_pack)


class _PackOverride:
    def __init__(self, inner: Any, pack: CompatibilityPack) -> None:
        self._inner = inner
        self._pack = pack

    @property
    def pack(self) -> CompatibilityPack:
        return self._pack

    def stream(self, *args: Any, **kwargs: Any):  # type: ignore[no-untyped-def]
        return self._inner.stream(*args, **kwargs)

    def complete(self, *args: Any, **kwargs: Any):  # type: ignore[no-untyped-def]
        return self._inner.complete(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)
