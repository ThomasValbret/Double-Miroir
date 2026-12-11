"""Normalize provider usage into a common shape (Lot 3).

Distinguishes measured vs estimated vs unknown. Reflection tokens that are
already included in output are not double-counted.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from math import isfinite
from typing import Any

from double_miroir.domain.entities import Budget


@dataclass
class NormalizedUsage:
    kind: str = "main"  # main | aux | embedding | tool | retry
    provider: str = ""
    model: str = ""
    input_tokens: int | None = None
    output_tokens: int | None = None
    reflection_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    total_tokens: int | None = None
    # measured | estimated | unknown
    quality: str = "unknown"
    reflection_included_in_output: bool = False
    raw: dict[str, Any] = field(default_factory=dict)
    cost_usd: float | None = None
    cost_source: str = "unknown"  # tariff_estimate | provider_reported | mock | unknown
    provider_reported_cost_usd: float | None = None
    latency_ms: float | None = None
    ttft_ms: float | None = None  # time to first token
    transmitted_chars: int | None = None

    def billable_output_tokens(self) -> int | None:
        out = self.output_tokens
        if out is None:
            return None
        if (
            self.reflection_tokens
            and not self.reflection_included_in_output
        ):
            return out + int(self.reflection_tokens)
        return out

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["billable_output_tokens"] = self.billable_output_tokens()
        return d


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
        return parsed if parsed >= 0 and float(value) == parsed else None
    except (TypeError, ValueError, OverflowError):
        return None


def _first_known(*values):
    return next((value for value in values if value is not None), None)


def normalize_usage(
    raw: dict[str, Any] | None,
    *,
    kind: str = "main",
    provider: str = "",
    model: str = "",
    cost_per_1k: float = 0.0,
    transmitted_chars: int | None = None,
    latency_ms: float | None = None,
    ttft_ms: float | None = None,
) -> NormalizedUsage:
    raw = dict(raw or {})
    # OpenAI / compat
    inp = _as_int(_first_known(raw.get("prompt_tokens"), raw.get("input_tokens")))
    out = _as_int(_first_known(raw.get("completion_tokens"), raw.get("output_tokens")))
    total = _as_int(raw.get("total_tokens"))
    details = raw.get("prompt_tokens_details")
    cached_from_details = (
        details.get("cached_tokens") if isinstance(details, dict) else None
    )
    cache_read = _as_int(
        _first_known(raw.get("cache_read_input_tokens"), cached_from_details,
                     raw.get("cached_content_token_count"),raw.get("cachedContentTokenCount"),raw.get("cacheReadTokens"))
    )
    cache_write = _as_int(
        _first_known(raw.get("cache_creation_input_tokens"),raw.get("cacheWriteTokens"))
    )
    # Anthropic streams may split input in message_start and output in message_delta.
    if inp is None:
        inp = _as_int(raw.get("input_tokens"))
    if out is None:
        out = _as_int(raw.get("output_tokens"))

    # Gemini usageMetadata
    if inp is None:
        inp = _as_int(raw.get("promptTokenCount"))
    if out is None:
        out = _as_int(raw.get("candidatesTokenCount"))
    if total is None:
        total = _as_int(raw.get("totalTokenCount"))
    if cache_read is None:
        cache_read = _as_int(raw.get("cachedContentTokenCount"))
    completion_details = raw.get("completion_tokens_details")
    reflection = _as_int(_first_known(
        raw.get("thoughtsTokenCount"), raw.get("reasoning_tokens"),
        completion_details.get("reasoning_tokens") if isinstance(completion_details, dict) else None,
    ))
    # Gemini / some OpenAI: thoughts often billed separately; OpenAI o-series
    # often folds reasoning into completion_tokens.
    reflection_included = bool(
        raw.get("reflection_included_in_output")
        or (
            reflection is not None
            and out is not None
            and (provider.startswith("openai") or provider in {"ollama-cloud", "ollama", "allmodels"})
            and isinstance(completion_details, dict)
            and "reasoning_tokens" in completion_details
        )
    )
    # If only total known, mark estimated split unknown.
    quality = "unknown"
    if inp is not None or out is not None or total is not None:
        quality = "measured" if (inp is not None and out is not None) or total is not None else "estimated"
    if not raw:
        quality = "unknown"

    if total is None and inp is not None and out is not None:
        total = inp + out
        if reflection and not reflection_included:
            total += reflection

    usage = NormalizedUsage(
        kind=kind,
        provider=provider,
        model=model,
        input_tokens=inp,
        output_tokens=out,
        reflection_tokens=reflection,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        total_tokens=total,
        quality=quality,
        reflection_included_in_output=reflection_included,
        raw=raw,
        transmitted_chars=transmitted_chars,
        latency_ms=latency_ms,
        ttft_ms=ttft_ms,
    )
    reported = raw.get("_openrouter_reported_cost_usd")
    if isinstance(reported, (int, float)) and not isinstance(reported, bool) and isfinite(reported) and reported >= 0:
        usage.provider_reported_cost_usd = float(reported)
        usage.cost_usd = float(reported)
        usage.cost_source = "provider_reported"
    else:
        usage.cost_usd = estimate_cost_usd(usage, cost_per_1k=cost_per_1k)
        if usage.cost_usd is not None:
            usage.cost_source = "mock" if provider.startswith("mock-") else "tariff_estimate"
    return usage


def estimate_cost_usd(usage: NormalizedUsage, *, cost_per_1k: float = 0.0) -> float | None:
    if usage.provider == "ollama-cloud" or (
            usage.provider == "openai" and usage.model and usage.kind != "embedding"):
        if usage.provider == "ollama-cloud":
            from double_miroir.adapters.providers.ollama_cloud import rates
            price = rates(usage.model)
        else:
            from double_miroir.adapters.providers.tariffs import openai_rates
            price = openai_rates(usage.model)
        out = usage.billable_output_tokens()
        if price is None or usage.input_tokens is None or out is None:
            return None
        if usage.input_tokens + out == 0:
            return None
        # Standard/peak estimate, no assumed cache or service-tier discount.
        # A total-only receipt cannot identify the input/output split. An
        # inconsistent larger total may hide billable usage: don't guess.
        if usage.total_tokens is not None and usage.total_tokens > usage.input_tokens + out:
            return None
        return (usage.input_tokens * price[0] + out * price[1]) / 1000000
    if usage.provider == "allmodels":
        # The rate used for admission is an enforced ceiling, not a tariff.
        # Until the provider returns a verified cost, keep actual cost unknown.
        return None
    if not isfinite(cost_per_1k) or cost_per_1k < 0:
        return None
    if cost_per_1k == 0:
        return 0.0 if usage.provider.startswith("mock-") else None
    # A single reported side cannot establish the complete price.
    # A flat tariff can use the full total, or both sides + separate reasoning.
    # No guessed cache discount: the pack has no cache-specific tariff.
    if usage.total_tokens is not None:
        billable = max(usage.total_tokens, (usage.input_tokens or 0) + (usage.billable_output_tokens() or 0))
    elif usage.input_tokens is not None and usage.output_tokens is not None:
        billable = usage.input_tokens + usage.billable_output_tokens()
    else:
        return None
    if billable == 0 and not usage.provider.startswith("mock-"):
        return None  # An empty counter is not authoritative evidence of a free request.
    return (billable / 1000.0) * float(cost_per_1k)


def apply_usage_to_budget(budget: Budget, usage: NormalizedUsage) -> Budget:
    """Apply measured/estimated cost to the run budget (mutates copy)."""
    extra = float(usage.cost_usd or 0.0)
    return budget.model_copy(
        update={
            "cost_usd_used": float(budget.cost_usd_used) + extra,
            "steps_used": int(budget.steps_used) + (1 if usage.kind in {"main", "retry", "main_after_tools",
                                                   "cognition.plan", "cognition.critic", "agent.delegate", "research.plan", "corpus.batch", "corpus.synthesize", "verify.claims"} else 0),
        }
    )
