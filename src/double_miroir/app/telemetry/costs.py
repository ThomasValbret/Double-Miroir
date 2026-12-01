"""Per-run cost accumulation stub."""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID


@dataclass
class CostEntry:
    label: str
    cost_usd: float


@dataclass
class CostTracker:
    """In-memory cost ledger; replace with OTEL / warehouse later."""

    _entries: dict[UUID, list[CostEntry]] = field(default_factory=dict)

    def record(self, run_id: UUID, cost_usd: float, *, label: str = "model") -> None:
        self._entries.setdefault(run_id, []).append(CostEntry(label=label, cost_usd=cost_usd))

    def total(self, run_id: UUID) -> float:
        return sum(e.cost_usd for e in self._entries.get(run_id, []))

    def entries(self, run_id: UUID) -> list[CostEntry]:
        return list(self._entries.get(run_id, []))
