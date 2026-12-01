"""Per-run / per-step cost accumulation with provider attribution."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import UUID


@dataclass
class CostEntry:
    label: str
    cost_usd: float
    provider: str | None = None
    model: str | None = None
    step: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    recorded_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class CostSummary:
    run_id: UUID
    total_usd: float
    by_label: dict[str, float]
    by_provider: dict[str, float]
    entries: list[CostEntry]


@dataclass
class CostTracker:
    """In-memory cost ledger with step/provider breakdown (phase-7 hardening)."""

    _entries: dict[UUID, list[CostEntry]] = field(default_factory=dict)

    def record(
        self,
        run_id: UUID,
        cost_usd: float,
        *,
        label: str = "model",
        provider: str | None = None,
        model: str | None = None,
        step: str | None = None,
        tokens_in: int = 0,
        tokens_out: int = 0,
    ) -> CostEntry:
        entry = CostEntry(
            label=label,
            cost_usd=cost_usd,
            provider=provider,
            model=model,
            step=step,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
        )
        self._entries.setdefault(run_id, []).append(entry)
        return entry

    def total(self, run_id: UUID) -> float:
        return sum(e.cost_usd for e in self._entries.get(run_id, []))

    def entries(self, run_id: UUID) -> list[CostEntry]:
        return list(self._entries.get(run_id, []))

    def summary(self, run_id: UUID) -> CostSummary:
        items = self.entries(run_id)
        by_label: dict[str, float] = {}
        by_provider: dict[str, float] = {}
        for e in items:
            by_label[e.label] = by_label.get(e.label, 0.0) + e.cost_usd
            key = e.provider or "unknown"
            by_provider[key] = by_provider.get(key, 0.0) + e.cost_usd
        return CostSummary(
            run_id=run_id,
            total_usd=sum(e.cost_usd for e in items),
            by_label=by_label,
            by_provider=by_provider,
            entries=items,
        )

    def estimate_from_usage(
        self,
        *,
        cost_per_1k_tokens_usd: float,
        tokens_in: int = 0,
        tokens_out: int = 0,
    ) -> float:
        tokens = tokens_in + tokens_out
        return (tokens / 1000.0) * cost_per_1k_tokens_usd
