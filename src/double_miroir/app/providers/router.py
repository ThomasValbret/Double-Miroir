"""Quality / cost / risk provider routing — policy decides, model proposes."""

from __future__ import annotations

from dataclasses import dataclass

from double_miroir.adapters.providers.base import CompatibilityPack
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.domain.entities import RoutingPreference
from double_miroir.domain.errors import DomainError, PolicyDeniedError


@dataclass(frozen=True)
class RoutingDecision:
    provider: str
    model: str
    score: float
    reason: str
    pack: CompatibilityPack


def _has_capability(pack: CompatibilityPack, name: str) -> bool:
    caps = pack.capabilities
    mapping = {
        "tools": caps.tools,
        "structured_json": caps.structured_json,
        "vision": caps.vision,
        "audio": caps.audio,
        "streaming": caps.streaming,
        "cache_prefix": caps.cache_prefix,
        "cited_search": caps.cited_search,
        "code_exec": caps.code_exec,
    }
    return bool(mapping.get(name, False))


class ProviderRouter:
    """Select a provider from compatibility packs using policy preferences."""

    def __init__(self, gateway: ProviderGateway | None = None) -> None:
        self.gateway = gateway or ProviderGateway()

    def score(self, pack: CompatibilityPack, prefs: RoutingPreference) -> float | None:
        if not pack.available:
            return None
        if pack.provider in prefs.exclude_providers:
            return None
        if pack.risk_score > prefs.max_risk:
            return None
        if prefs.max_cost_per_1k is not None and pack.cost_per_1k_tokens_usd > prefs.max_cost_per_1k:
            return None
        if prefs.data_residency and pack.data_residency not in {
            prefs.data_residency,
            "any",
        }:
            return None
        for tool in prefs.require_tools:
            if tool not in pack.supported_tools:
                return None
        for cap in prefs.require_capabilities:
            if not _has_capability(pack, cap):
                return None

        # Blend: prefer_quality=1 → quality; 0 → inverse cost.
        cost_norm = min(1.0, pack.cost_per_1k_tokens_usd / 0.01) if pack.cost_per_1k_tokens_usd else 0.0
        cost_score = 1.0 - cost_norm
        risk_penalty = pack.risk_score
        q = prefs.prefer_quality
        return (q * pack.quality_score) + ((1.0 - q) * cost_score) - (0.25 * risk_penalty)

    def route(self, prefs: RoutingPreference | None = None) -> RoutingDecision:
        prefs = prefs or RoutingPreference()
        ranked: list[tuple[float, CompatibilityPack]] = []
        for pack in self.gateway.list_packs():
            s = self.score(pack, prefs)
            if s is not None:
                ranked.append((s, pack))
        if not ranked:
            raise PolicyDeniedError(
                "No provider satisfies routing policy "
                f"(max_risk={prefs.max_risk}, tools={prefs.require_tools})"
            )
        ranked.sort(key=lambda item: item[0], reverse=True)
        score, pack = ranked[0]
        reason = (
            f"selected {pack.provider} score={score:.3f} "
            f"quality={pack.quality_score} cost={pack.cost_per_1k_tokens_usd} "
            f"risk={pack.risk_score}"
        )
        return RoutingDecision(
            provider=pack.provider,
            model=pack.model,
            score=score,
            reason=reason,
            pack=pack,
        )

    def require_named(self, provider: str) -> RoutingDecision:
        pack = self.gateway.get(provider).pack
        if not self.gateway.is_available(provider):
            raise DomainError(f"Provider {provider} is unavailable")
        return RoutingDecision(
            provider=pack.provider,
            model=pack.model,
            score=pack.quality_score,
            reason=f"explicit lock {provider}",
            pack=pack,
        )
