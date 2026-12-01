"""Model gateway — selects a provider and keeps it stable for a run."""

from __future__ import annotations

from uuid import UUID

from double_miroir.adapters.providers.base import CompatibilityPack, Provider
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.adapters.providers.mock_beta import MockBetaProvider
from double_miroir.domain.errors import DomainError, NotFoundError


class ProviderGateway:
    """Registry of mockable providers with per-run lock-in."""

    def __init__(self) -> None:
        self._providers: dict[str, Provider] = {}
        self._run_lock: dict[UUID, str] = {}
        self.register(MockAlphaProvider())
        self.register(MockBetaProvider())

    def register(self, provider: Provider) -> None:
        self._providers[provider.pack.provider] = provider

    def list_packs(self) -> list[CompatibilityPack]:
        return [p.pack for p in self._providers.values()]

    def get(self, name: str) -> Provider:
        try:
            return self._providers[name]
        except KeyError as exc:
            raise NotFoundError(f"Unknown provider {name}") from exc

    def bind_run(self, run_id: UUID, provider_name: str) -> Provider:
        """Lock provider for the run. Rebinding to another provider is refused."""
        existing = self._run_lock.get(run_id)
        if existing is not None and existing != provider_name:
            raise DomainError(
                f"Provider already locked for run {run_id} as {existing}; "
                "failover requires a new run + portable checkpoint"
            )
        provider = self.get(provider_name)
        self._run_lock[run_id] = provider_name
        return provider

    def provider_for_run(self, run_id: UUID) -> Provider:
        name = self._run_lock.get(run_id)
        if name is None:
            raise DomainError(f"No provider bound for run {run_id}")
        return self.get(name)
