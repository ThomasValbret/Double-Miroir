"""Generation ceiling + completion outcome helpers (Lot 1 qualité)."""

from double_miroir.app.generation.ceiling import (
    AUTO_CEILING,
    GenerationBudget,
    InvalidCeilingError,
    parse_ceiling_value,
    resolve_generation_budget,
)
from double_miroir.app.generation.outcome import (
    CompletionOutcome,
    outcome_from_finish,
    terminal_state_for_outcome,
)

__all__ = [
    "AUTO_CEILING",
    "CompletionOutcome",
    "GenerationBudget",
    "InvalidCeilingError",
    "outcome_from_finish",
    "parse_ceiling_value",
    "resolve_generation_budget",
    "terminal_state_for_outcome",
]
