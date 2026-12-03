"""Build a live Provider from a ProviderConnection (secrets stay in-process)."""

from __future__ import annotations

from typing import Any

from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.packs import (
    anthropic_pack,
    mistral_pack,
    ollama_pack,
    openai_compatible_pack,
    openai_pack,
)
from double_miroir.app.connections.service import ConnectionService, ProviderConnection
from double_miroir.domain.errors import DomainError


def materialize_provider(
    connections: ConnectionService, conn: ProviderConnection, *, model: str = ""
) -> Any:
    """Instantiate an HTTP provider for an enabled connection."""
    if not conn.enabled:
        raise DomainError("connexion désactivée")
    wire = (model or (conn.models[0] if conn.models else "")).strip()
    if not wire:
        raise DomainError("modèle requis")
    secret = connections.reveal_secret(conn.id)
    kind = conn.kind
    base = (conn.base_url or "").strip()

    if kind == "openai":
        return OpenAICompatibleProvider(
            pack=openai_pack(model=wire),
            base_url=base or "https://api.openai.com/v1",
            api_key=secret,
        )
    if kind == "mistral":
        return OpenAICompatibleProvider(
            pack=mistral_pack(model=wire),
            base_url=base or "https://api.mistral.ai/v1",
            api_key=secret,
        )
    if kind == "openai-compatible":
        if not base:
            raise DomainError("base_url requis pour openai-compatible")
        return OpenAICompatibleProvider(
            pack=openai_compatible_pack(model=wire),
            base_url=base,
            api_key=secret,
        )
    if kind == "ollama":
        return OpenAICompatibleProvider(
            pack=ollama_pack(model=wire),
            base_url=base or "http://127.0.0.1:11434/v1",
            api_key=secret or "ollama",
        )
    if kind == "anthropic":
        from double_miroir.adapters.providers.anthropic import AnthropicProvider

        return AnthropicProvider(
            pack=anthropic_pack(model=wire),
            api_key=secret,
            base_url=base or "https://api.anthropic.com",
        )
    if kind == "gemini":
        from double_miroir.adapters.providers.base import (
            CompatibilityPack,
            ProviderCapabilities,
        )
        from double_miroir.adapters.providers.gemini import GeminiProvider

        pack = CompatibilityPack(
            provider="gemini",
            model=wire,
            capabilities=ProviderCapabilities(
                streaming=True,
                tools=True,
                structured_json=True,
                vision=True,
                context_tokens=1_000_000,
            ),
            prompt_adaptation=f"PROVIDER ADAPTATION gemini/{wire}",
            tool_dialect="gemini-tools",
            supported_tools=("search.cited", "files.read", "code.exec", "memory.recall"),
            available=True,
        )
        return GeminiProvider(pack=pack, api_key=secret)
    raise DomainError(f"kind non matérialisable: {kind}")


def sync_connection_to_gateway(
    gateway: Any, connections: ConnectionService, conn: ProviderConnection
) -> None:
    """Register/replace the gateway entry for this connection's kind."""
    if not conn.enabled:
        return
    try:
        prov = materialize_provider(connections, conn)
    except Exception:
        return
    gateway.register(prov)
