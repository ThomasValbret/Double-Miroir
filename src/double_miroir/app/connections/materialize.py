"""Build a live Provider from a ProviderConnection (secrets stay in-process)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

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
from double_miroir.app.tools.execution_allowlist import CHAT_SUPPORTED_TOOLS


def connection_alias(connection_id: UUID) -> str:
    """Gateway alias unique per connection (A≠B even for same kind)."""
    return f"conn:{connection_id}"


def materialize_provider(
    connections: ConnectionService, conn: ProviderConnection, *, model: str = ""
) -> Any:
    """Instantiate an HTTP provider for an enabled connection."""
    if not conn.enabled:
        raise DomainError("connexion désactivée")
    wire = (model or (conn.models[0] if conn.models else "")).strip()
    if not wire:
        raise DomainError("modèle requis")
    secret = connections.reveal_secret(conn.id, expected_revision=conn.revision)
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
            supported_tools=CHAT_SUPPORTED_TOOLS,
            available=True,
        )
        return GeminiProvider(pack=pack, api_key=secret,
                              base_url=base or "https://generativelanguage.googleapis.com/v1beta")
    raise DomainError(f"kind non matérialisable: {kind}")


def sync_connection_to_gateway(
    gateway: Any, connections: ConnectionService, conn: ProviderConnection
) -> None:
    """Reconcile the entire kind from the authority, never a stale UI row.

    Private credentials are never registered under a global kind alias.
    An ambiguous kind has no default. Every explicit connection gets its
    own alias; admission still checks owner and current revision.
    """
    kind = conn.kind
    # Invalidate first; even a failed store read must not leave the old alias.
    gateway.unregister(kind)
    gateway.unregister(connection_alias(conn.id))
    rows = [c for c in connections.list() if c.kind == kind]
    for row in rows:
        gateway.unregister(connection_alias(row.id))
    enabled = [row for row in rows if row.enabled]
    failures = []
    for row in enabled:
        try:
            prov = materialize_provider(connections, row)
        except Exception as exc:
            failures.append((row.id, type(exc).__name__))
            continue
        gateway.register_alias(connection_alias(row.id), prov)
        if len(enabled) == 1 and row.profile_id is None:
            gateway.register_alias(kind, prov)
    if failures:
        # Only safe identifiers; secrets and endpoints never enter the error.
        import logging
        logging.getLogger(__name__).warning("Unavailable connection materialization: %s", failures)
        if any(cid == conn.id for cid, _ in failures):
            raise DomainError("Connection stored but transport unavailable; check configuration")
