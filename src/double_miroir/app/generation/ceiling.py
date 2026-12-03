"""Persistent generation ceiling — Auto / 32768+, no //4 heuristic.

Priority for explicit overrides: turn > thread > profile > Auto default.
Budgets stay separate: window / input / output / reserve / effort.
Model max_output applies to Auto *and* explicit overrides.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from double_miroir.domain.errors import DomainError


# Default Auto ceiling: roomy enough for long answers; still capped by window.
AUTO_CEILING = 32_768
DEFAULT_RESERVE = 256
MIN_OUTPUT = 64


class InvalidCeilingError(DomainError):
    """Ceiling value is neither Auto/inherit nor a positive integer."""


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
    fits: bool = True
    adjustment_reason: str = ""
    requested_output: int = 0
    provider_max_output: int | None = None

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
            "fits": self.fits,
            "adjustment_reason": self.adjustment_reason,
            "requested_output": self.requested_output,
            "provider_max_output": self.provider_max_output,
        }


def parse_ceiling_value(
    value: Any,
    *,
    allow_empty_as_auto: bool = True,
    allow_inherit: bool = False,
) -> tuple[str | int, bool]:
    """Return (raw, is_auto).

    - None / '' / 'auto' → Auto when ``allow_empty_as_auto``.
    - '' with ``allow_inherit`` → treat as inherit sentinel (caller skips).
    - Invalid non-empty text → ``InvalidCeilingError`` (never silent Auto).
    """
    if value is None:
        if allow_empty_as_auto:
            return "auto", True
        raise InvalidCeilingError("plafond manquant")
    if isinstance(value, bool):
        raise InvalidCeilingError("plafond booléen invalide")
    if isinstance(value, (int, float)):
        n = int(value)
        if n <= 0:
            raise InvalidCeilingError(f"plafond invalide: {value!r}")
        return n, False
    text = str(value).strip().lower()
    if not text:
        if allow_inherit:
            return "", True  # inherit / empty
        if allow_empty_as_auto:
            return "auto", True
        raise InvalidCeilingError("plafond vide")
    if allow_inherit and text in {"inherit", "hériter", "heriter", "parent"}:
        return "", True
    if text in {"auto", "automatic", "default"}:
        return "auto", True
    try:
        n = int(text)
    except ValueError as exc:
        raise InvalidCeilingError(f"plafond invalide: {value!r}") from exc
    if n <= 0:
        raise InvalidCeilingError(f"plafond invalide: {value!r}")
    return n, False


def _parse_ceiling(value: Any) -> tuple[str | int, bool]:
    """Lenient parse for resolve path (legacy callers). Prefer parse_ceiling_value."""
    try:
        return parse_ceiling_value(value, allow_empty_as_auto=True)
    except InvalidCeilingError:
        return "auto", True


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
    strict_ceilings: bool = False,
) -> GenerationBudget:
    """Resolve output ceiling with turn > thread > profile > Auto priority.

    Never uses ``context_tokens // 4``. Output is capped so
    ``input + output + reserve <= window``. Model ``max_output_tokens`` caps
    Auto *and* explicit ceilings. When residual room is below ``MIN_OUTPUT``,
    ``fits`` is False and no provider call should proceed.
    """
    window = max(512, int(context_tokens or 8192))
    reserve_n = max(32, int(reserve))
    input_n = max(0, int(input_tokens))
    effort_norm = (effort or "auto").strip().lower() or "auto"
    # Most specific non-empty override wins (inherit = empty/None).
    # Explicit Auto at a level beats parent numbers.
    source = "auto"
    raw: str | int = "auto"
    is_auto = True
    for label, value in (
        ("turn", turn_ceiling),
        ("thread", thread_ceiling),
        ("profile", profile_ceiling),
    ):
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, str) and value.strip().lower() in {
            "inherit",
            "hériter",
            "heriter",
            "parent",
        }:
            continue
        if strict_ceilings:
            parsed, auto = parse_ceiling_value(value, allow_empty_as_auto=True)
        else:
            parsed, auto = _parse_ceiling(value)
        if auto:
            source = "auto"
            raw = "auto"
            is_auto = True
            break
        source = label
        raw = parsed
        is_auto = False
        break

    reasons: list[str] = []
    if is_auto:
        desired = int(auto_ceiling)
        raw = "auto"
        source = "auto"
    else:
        desired = int(raw)

    requested = desired
    provider_cap = (
        int(provider_max_output)
        if provider_max_output is not None and int(provider_max_output) > 0
        else None
    )
    # Model limit applies to Auto *and* explicit user ceilings.
    if provider_cap is not None and desired > provider_cap:
        desired = provider_cap
        reasons.append(f"capped_by_model_max:{provider_cap}")

    # Hard room left in the window after input + reserve.
    room = window - input_n - reserve_n
    if room < MIN_OUTPUT:
        # Do NOT force 64 when the plan already overflows the window.
        return GenerationBudget(
            window=window,
            input_tokens=input_n,
            output_tokens=0,
            reserve=reserve_n,
            effort=effort_norm,
            ceiling_source=source,
            ceiling_raw=raw,
            context_tokens=window,
            fits=False,
            adjustment_reason="input_exceeds_window",
            requested_output=requested,
            provider_max_output=provider_cap,
        )

    output = min(desired, room, window - reserve_n)
    if output < desired:
        reasons.append(f"capped_by_window_room:{room}")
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
        fits=True,
        adjustment_reason=";".join(reasons),
        requested_output=requested,
        provider_max_output=provider_cap,
    )
