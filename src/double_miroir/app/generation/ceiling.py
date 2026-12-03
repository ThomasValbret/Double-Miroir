"""Persistent generation ceiling — Auto / 32768+, no //4 heuristic.

Priority for explicit overrides: turn > thread > profile > Auto default.
Budgets stay separate: window / input / output / reserve / effort.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


# Default Auto ceiling: roomy enough for long answers; still capped by window.
AUTO_CEILING = 32_768
DEFAULT_RESERVE = 256
MIN_OUTPUT = 64


@dataclass(frozen=True)
class GenerationBudget:
    """Separated token budgets for one turn."""

    window: int
    input_tokens: int
    output_tokens: int
    reserve: int
    effort: str
    ceiling_source: str  # auto | profile | thread | turn
    ceiling_raw: str | int  # "auto" or explicit int
    context_tokens: int  # alias of window (provider pack)

    def as_dict(self) -> dict[str, Any]:
        return {
            "window": self.window,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "reserve": self.reserve,
            "effort": self.effort,
            "ceiling_source": self.ceiling_source,
            "ceiling_raw": self.ceiling_raw,
            "context_tokens": self.context_tokens,
            "main_max_tokens": self.output_tokens,
        }


def _parse_ceiling(value: Any) -> tuple[str | int, bool]:
    """Return (raw, is_auto). Empty / None / 'auto' → Auto."""
    if value is None:
        return "auto", True
    if isinstance(value, bool):
        return "auto", True
    if isinstance(value, (int, float)):
        n = int(value)
        if n <= 0:
            return "auto", True
        return n, False
    text = str(value).strip().lower()
    if not text or text in {"auto", "automatic", "default"}:
        return "auto", True
    try:
        n = int(text)
    except ValueError:
        return "auto", True
    if n <= 0:
        return "auto", True
    return n, False


def resolve_generation_budget(
    *,
    context_tokens: int,
    input_tokens: int = 0,
    effort: str = "auto",
    profile_ceiling: Any = None,
    thread_ceiling: Any = None,
    turn_ceiling: Any = None,
    reserve: int = DEFAULT_RESERVE,
    auto_ceiling: int = AUTO_CEILING,
    provider_max_output: int | None = None,
) -> GenerationBudget:
    """Resolve output ceiling with turn > thread > profile > Auto priority.

    Never uses ``context_tokens // 4``. Output is capped so
    ``input + output + reserve <= window``. Auto also respects an optional
    provider ``max_output_tokens`` soft limit (explicit ceilings may still
    request 32768+ when the window allows).
    """
    window = max(512, int(context_tokens or 8192))
    reserve_n = max(32, int(reserve))
    input_n = max(0, int(input_tokens))
    effort_norm = (effort or "auto").strip().lower() or "auto"

    # Most specific explicit override wins.
    source = "auto"
    raw: str | int = "auto"
    is_auto = True
    for label, value in (
        ("turn", turn_ceiling),
        ("thread", thread_ceiling),
        ("profile", profile_ceiling),
    ):
        parsed, auto = _parse_ceiling(value)
        if not auto:
            source = label
            raw = parsed
            is_auto = False
            break

    if is_auto:
        desired = int(auto_ceiling)
        if provider_max_output is not None and int(provider_max_output) > 0:
            desired = min(desired, int(provider_max_output))
        raw = "auto"
        source = "auto"
    else:
        desired = int(raw)

    # Hard room left in the window after input + reserve.
    room = max(MIN_OUTPUT, window - input_n - reserve_n)
    # Auto never asks for more than room, but may request up to AUTO_CEILING
    # when the window allows (32768+ on large contexts).
    output = min(desired, room, window - reserve_n)
    output = max(MIN_OUTPUT, int(output))

    return GenerationBudget(
        window=window,
        input_tokens=input_n,
        output_tokens=output,
        reserve=reserve_n,
        effort=effort_norm,
        ceiling_source=source,
        ceiling_raw=raw,
        context_tokens=window,
    )
