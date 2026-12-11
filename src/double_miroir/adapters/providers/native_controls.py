"""Conservative model/transport contract for explicit native overrides.

Unknown compatible servers are not assumed to implement optional knobs.
Defaults below describe the harness, not undocumented vendor defaults.
"""
from __future__ import annotations

import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from double_miroir.domain.errors import DomainError


class NativeModelSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    temperature: float | None = Field(default=None, ge=0, le=2, allow_inf_nan=False)
    top_p: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    top_k: int | None = Field(default=None, ge=1, le=1000, strict=True)
    frequency_penalty: float | None = Field(default=None, ge=-2, le=2, allow_inf_nan=False)
    presence_penalty: float | None = Field(default=None, ge=-2, le=2, allow_inf_nan=False)
    seed: int | None = Field(default=None, ge=0, le=2147483647, strict=True)
    reasoning_effort: Literal["none", "low", "medium", "high", "xhigh", "max"] | None = None
    reasoning_budget: int | None = Field(default=None, ge=128, le=32768, strict=True)
    max_context_tokens: int | None = Field(default=None, ge=1024, le=10_000_000, strict=True)
    max_prompt_tokens: int | None = Field(default=None, ge=128, le=10_000_000, strict=True)
    max_output_tokens: int | None = Field(default=None, ge=64, le=10_000_000, strict=True)


SAMPLING_FIELDS = frozenset({"top_p", "top_k", "frequency_penalty", "presence_penalty", "seed"})


def capability_matrix(pack):
    p, m, c = pack.provider.lower(), pack.model.lower(), pack.capabilities
    matrix = {}
    def number(key, lo, hi, integer=False, **extra):
        matrix[key] = {"min": lo, "max": hi, "integer": integer, "default": None, **extra}
    if c.supports_temperature:
        number("temperature", 0, 1 if p == "anthropic" else 2)
    if p == "openai" and c.supports_temperature and re.match(r"^(gpt-4o(?:-mini)?|gpt-3\.5-turbo)(?:-|$)", m):
        number("top_p", 0, 1)
        number("frequency_penalty", -2, 2)
        number("presence_penalty", -2, 2)
        number("seed", 0, 2147483647, True)
    elif p == "anthropic" and c.supports_temperature and m.startswith("claude-3"):
        number("top_p", 0, 1)
        number("top_k", 1, 1000, True)
    elif p == "gemini" and re.match(r"^gemini-(2\.0|2\.5)-(flash|pro)(?:$|-\d{3}$)", m):
        number("top_p", 0, 1)
        number("seed", 0, 2147483647, True)
        if m.startswith("gemini-2.0-flash"):
            number("top_k", 1, 64, True)
    if p == "openai" and c.supports_reasoning_effort and tools_require_effort_none(pack.provider, pack.model):
        matrix["reasoning_effort"] = {"choices": ["none", "low", "medium", "high", "xhigh", "max"], "default": None}
    elif p == "openai" and c.supports_reasoning_effort and re.match(r"^(gpt-5(?:-mini|-nano)?|o3(?:-mini)?|o4-mini)(?:$|-\d{4}-)", m):
        matrix["reasoning_effort"] = {"choices": ["low", "medium", "high"], "default": None}
    if p == "anthropic" and c.supports_thinking and re.match(r"^(claude-3-7-sonnet|claude-sonnet-4|claude-opus-4)(?:$|-\d{8}$)", m):
        number("reasoning_budget", 1024, min(32768, (c.max_output_tokens or 32769)-1), True)
    elif p == "gemini" and c.supports_thinking and m.startswith("gemini-2.5-"):
        if re.match(r"^gemini-2\.5-(flash|pro)(?:$|-\d{3}$)", m):
            number("reasoning_budget", 128, 24576 if "flash" in m else 32768, True)
    number("max_context_tokens", 1024, c.context_tokens or 8192, True)
    number("max_prompt_tokens", 128, c.context_tokens or 8192, True)
    if (c.max_output_tokens or c.context_tokens or 8192) >= 64:
        number("max_output_tokens", 64, c.max_output_tokens or c.context_tokens or 8192, True)
    return matrix


def validate_native(pack, values, effort="auto"):
    """Fail closed before persistence or dispatch, return only explicit knobs."""
    from pydantic import ValidationError
    try:
        clean = NativeModelSettings.model_validate(values).model_dump(exclude_none=True)
    except ValidationError as exc:
        raise DomainError("Invalid native settings: " + str(exc)) from exc
    matrix = capability_matrix(pack)
    for k, v in clean.items():
        spec = matrix.get(k)
        if not spec:
            raise DomainError(f"{k} unsupported by {pack.provider}/{pack.model}")
        if "choices" in spec:
            if v not in spec["choices"]:
                raise DomainError(f"Unsupported {k} value")
        elif not spec["min"] <= v <= spec["max"]:
            raise DomainError(f"{k} outside declared model bounds")
    if pack.provider == "anthropic" and "temperature" in clean and "top_p" in clean:
        raise DomainError("Anthropic: choose temperature or top_p, not both")
    if "reasoning_budget" in clean and "max_output_tokens" in clean and clean["reasoning_budget"] >= clean["max_output_tokens"]:
        raise DomainError("Reasoning budget must be below output ceiling")
    if "temperature" in clean and (clean.get("reasoning_effort") or
            (pack.provider == "anthropic" and clean.get("reasoning_budget"))):
        raise DomainError("Temperature incompatible with explicit reasoning")
    return clean


def explicit_wire(pack, settings):
    opts = {k: settings[k] for k in SAMPLING_FIELDS if k in settings}
    if settings.get("reasoning_effort") is not None:
        opts["reasoning_effort"] = settings["reasoning_effort"]
    budget = settings.get("reasoning_budget")
    if budget is not None:
        if pack.provider == "anthropic":
            opts["thinking"] = {"type": "enabled", "budget_tokens": budget}
        elif pack.provider == "gemini":
            opts["thinkingConfig"] = {"thinkingBudget": budget, "includeThoughts": True}
    return opts


def tools_require_effort_none(provider, model):
    """Qualified Chat Completions restriction, observed in the Dec 11 campaign.

    Do not generalize to all OpenAI-compatible servers or all reasoning models.
    """
    return provider.lower() == "openai" and bool(
        re.fullmatch(r"gpt-6-luna(?:-\d{4}-\d{2}-\d{2})?", model.lower()))


def effective_tool_options(provider, model, tools, options):
    """A tool-bearing Luna request cannot carry non-none native effort.

    Apply this same transformation in the measured request and the adapter.
    The host still controls planning, tools and auxiliary calls; only native
    reasoning of this particular Chat Completions request is disabled.
    """
    out = dict(options or {})
    if tools and tools_require_effort_none(provider, model):
        out["reasoning_effort"] = "none"
    return out


def native_sampling_wire(dialect, options):
    """Same native keys for request measurement and actual serializers."""
    opts = options or {}
    gemini = dialect.lower().startswith(("gemini", "google"))
    names = {"top_p": "topP", "top_k": "topK", "frequency_penalty": "frequencyPenalty",
             "presence_penalty": "presencePenalty", "seed": "seed"} if gemini else {}
    return {names.get(k, k): opts[k] for k in sorted(SAMPLING_FIELDS) if k in opts}


def model_key(pack, conn=None):
    import json
    return json.dumps([str(conn.id) if conn else None, pack.provider, pack.model],
                      ensure_ascii=False, separators=(",", ":"))
