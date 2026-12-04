"""Model gateway — selects a provider and keeps it stable for a run."""

from __future__ import annotations

from uuid import UUID

from double_miroir.adapters.providers.base import CompatibilityPack, Provider
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.adapters.providers.mock_beta import MockBetaProvider
from double_miroir.adapters.providers.mock_gamma import MockGammaProvider
from double_miroir.domain.errors import DomainError, NotFoundError


class ProviderGateway:
    """Registry of mockable + HTTP providers with per-run lock-in."""

    def __init__(self, *, register_http: bool = True) -> None:
        self._providers: dict[str, Provider] = {}
        self._run_lock: dict[UUID, str] = {}
        self._unavailable: set[str] = set()
        self.register(MockAlphaProvider())
        self.register(MockBetaProvider())
        self.register(MockGammaProvider())
        if register_http:
            from double_miroir.adapters.providers.registry import register_http_providers

            register_http_providers(self)

    def register(self, provider: Provider) -> None:
        self._providers[provider.pack.provider] = provider

    def register_alias(self, alias: str, provider: Provider) -> None:
        """Register under an explicit key (e.g. conn:<uuid>) without changing pack.provider."""
        self._providers[alias] = provider
        self._unavailable.discard(alias)

    def unregister(self, name: str) -> None:
        self._providers.pop(name, None)
        self._unavailable.discard(name)

    def resolve(self, name: str, *, model: str = "") -> Provider:
        """Get provider and optionally bind an explicit wire model id."""
        from double_miroir.adapters.providers.model_bind import bind_provider_model

        provider = self.get(name)
        if model and model != provider.pack.model:
            return bind_provider_model(provider, model)
        return provider

    def list_packs(self) -> list[CompatibilityPack]:
        packs: list[CompatibilityPack] = []
        for name, provider in self._providers.items():
            pack = provider.pack
            if name in self._unavailable and pack.available:
                pack = CompatibilityPack(
                    provider=pack.provider,
                    model=pack.model,
                    capabilities=pack.capabilities,
                    prompt_adaptation=pack.prompt_adaptation,
                    cost_per_1k_tokens_usd=pack.cost_per_1k_tokens_usd,
                    resume_strategy=pack.resume_strategy,
                    quality_score=pack.quality_score,
                    risk_score=pack.risk_score,
                    data_residency=pack.data_residency,
                    tool_dialect=pack.tool_dialect,
                    supported_tools=pack.supported_tools,
                    error_rate=pack.error_rate,
                    available=False,
                )
            packs.append(pack)
        return packs

    def mark_unavailable(self, name: str) -> None:
        """Simulate provider outage for failover tests (policy-side, not model)."""
        if name not in self._providers:
            raise NotFoundError(f"Unknown provider {name}")
        self._unavailable.add(name)

    def mark_available(self, name: str) -> None:
        self._unavailable.discard(name)

    def is_available(self, name: str) -> bool:
        return name in self._providers and name not in self._unavailable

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
        if not self.is_available(provider_name):
            raise DomainError(f"Provider {provider_name} is unavailable")
        provider = self.get(provider_name)
        self._run_lock[run_id] = provider_name
        return provider

    def provider_for_run(self, run_id: UUID) -> Provider:
        name = self._run_lock.get(run_id)
        if name is None:
            raise DomainError(f"No provider bound for run {run_id}")
        return self.get(name)

    def unlock_run(self, run_id: UUID) -> None:
        self._run_lock.pop(run_id, None)

    def resolve_aux(self, preferred: str | None = None) -> Provider:
        """Pick an aux provider for extract / intake helpers (same gateway path).

        Prefer a real registered provider when available. Mocks (``mock-gamma``
        etc.) are last-resort only — never chosen just because they are always
        registered alongside HTTP adapters.
        """
        if preferred and self.is_available(preferred):
            return self.get(preferred)
        for name in (
            "ollama",
            "openai-compatible",
            "gemini",
            "openai",
            "mistral",
            "anthropic",
            "groq",
            "deepseek",
            "cohere",
            "azure-openai",
        ):
            if self.is_available(name):
                return self.get(name)
        for name, provider in self._providers.items():
            if name.startswith("mock-") or name.startswith("conn:"):
                continue
            if self.is_available(name):
                return provider
        for name in ("mock-gamma", "mock-alpha", "mock-beta"):
            if self.is_available(name):
                return self.get(name)
        return next(iter(self._providers.values()))
