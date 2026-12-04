"""Persistent generation ceiling — Auto / 32768+, no //4 heuristic.

Priority for explicit overrides: turn > thread > profile > Auto default.
Budgets stay separate: window / input / margin / model output limit /
requested ceiling / effective ceiling / reasoning.
Model max_output applies to Auto *and* explicit overrides.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from double_miroir.domain.errors import DomainError


# Default Auto ceiling: roomy enough for long answers; still capped by window.
AUTO_CEILING = 32_768
DEFAULT_RESERVE = 256
DEFAULT_MARGIN = 256
MIN_OUTPUT = 64


class InvalidCeilingError(DomainError):
    """Ceiling value is neither Auto/inherit nor a positive integer."""


@dataclass(frozen=True)
class GenerationBudget:
    """Separated token budgets for one turn / call.

    Fields (distinct):
    - window: provider context window
    - input_tokens: measured prepared-body estimate
    - margin: safety margin held outside output (alias of reserve historically)
    - model_output_limit: provider max_output_tokens (or None)
    - requested_output / ceiling_requested: raw desired before caps
    - output_tokens / effective_ceiling: what we actually allow
    - reasoning_tokens: reserved once when effort overlaps completion budget
    """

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
    margin: int = DEFAULT_MARGIN
    reasoning_tokens: int = 0
    measure_quality: str = ""

    @property
    def model_output_limit(self) -> int | None:
        return self.provider_max_output

    @property
    def ceiling_requested(self) -> int:
        return self.requested_output

    @property
    def effective_ceiling(self) -> int:
        return self.output_tokens

    def as_dict(self) -> dict[str, Any]:
        return {
            "window": self.window,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "reserve": self.reserve,
            "margin": self.margin,
            "effort": self.effort,
            "ceiling_source": self.ceiling_source,
            "ceiling_raw": self.ceiling_raw,
            "context_tokens": self.context_tokens,
            "main_max_tokens": self.output_tokens,
            "fits": self.fits,
            "adjustment_reason": self.adjustment_reason,
            "requested_output": self.requested_output,
            "ceiling_requested": self.requested_output,
            "effective_ceiling": self.output_tokens,
            "provider_max_output": self.provider_max_output,
            "model_output_limit": self.provider_max_output,
            "reasoning_tokens": self.reasoning_tokens,
            "measure_quality": self.measure_quality,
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
    Auto is never conflated with inherit: inherit skips the level; Auto wins.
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


def _reasoning_reserve(effort: str, *, requested: int) -> int:
    """Hold reasoning tokens once when effort implies shared completion budget.

    Conservative: medium/high efforts reserve a slice that is *not* double-counted
    against output — we subtract from room once via this field on the budget.
    """
    e = (effort or "auto").strip().lower()
    if e in {"", "auto", "none", "minimal", "low"}:
        return 0
    if e in {"medium", "balanced"}:
        return min(1024, max(0, requested // 8))
    if e in {"high", "xhigh", "max"}:
        return min(4096, max(0, requested // 4))
    return 0


def resolve_generation_budget(
    *,
    context_tokens: int,
    input_tokens: int = 0,
    effort: str = "auto",
    profile_ceiling: Any = None,
    thread_ceiling: Any = None,
    turn_ceiling: Any = None,
    reserve: int = DEFAULT_RESERVE,
    margin: int | None = None,
    auto_ceiling: int = AUTO_CEILING,
    provider_max_output: int | None = None,
    strict_ceilings: bool = False,
    measure_quality: str = "",
) -> GenerationBudget:
    """Resolve output ceiling with turn > thread > profile > Auto priority.

    Never uses ``context_tokens // 4``. Output is capped so
    ``input + output + margin + reasoning <= window``. Model ``max_output_tokens``
    caps Auto *and* explicit ceilings. When residual room is below ``MIN_OUTPUT``,
    ``fits`` is False and no provider call should proceed.
    """
    window = max(512, int(context_tokens or 8192))
    margin_n = max(32, int(margin if margin is not None else reserve))
    reserve_n = margin_n  # historical alias kept in lock / manifests
    input_n = max(0, int(input_tokens))
    effort_norm = (effort or "auto").strip().lower() or "auto"
    # Most specific non-empty override wins (inherit = empty/None).
    # Explicit Auto at a level beats parent numbers — Auto ≠ inherit.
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

    reasoning = _reasoning_reserve(effort_norm, requested=desired)

    # Hard room left in the window after input + margin + reasoning.
    room = window - input_n - margin_n - reasoning
    if room < MIN_OUTPUT or desired < MIN_OUTPUT:
        # Do NOT force 64 when the plan already overflows the window.
        return GenerationBudget(
            window=window,
            input_tokens=input_n,
            output_tokens=0,
            reserve=reserve_n,
            margin=margin_n,
            effort=effort_norm,
            ceiling_source=source,
            ceiling_raw=raw,
            context_tokens=window,
            fits=False,
            adjustment_reason="output_below_harness_minimum" if desired < MIN_OUTPUT else "input_exceeds_window",
            requested_output=requested,
            provider_max_output=provider_cap,
            reasoning_tokens=reasoning,
            measure_quality=measure_quality,
        )

    output = min(desired, room, window - margin_n)
    if output < desired:
        reasons.append(f"capped_by_window_room:{room}")
    output = max(MIN_OUTPUT, int(output))

    return GenerationBudget(
        window=window,
        input_tokens=input_n,
        output_tokens=output,
        reserve=reserve_n,
        margin=margin_n,
        effort=effort_norm,
        ceiling_source=source,
        ceiling_raw=raw,
        context_tokens=window,
        fits=True,
        adjustment_reason=";".join(reasons),
        requested_output=requested,
        provider_max_output=provider_cap,
        reasoning_tokens=reasoning,
        measure_quality=measure_quality,
    )
