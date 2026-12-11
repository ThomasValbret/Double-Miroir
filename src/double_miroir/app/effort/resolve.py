"""Map Auto/Rapide/Approfondi to provider-native reasoning / thinking params.

Auto keeps the chosen model and resolves an effort level adapted to that
model/endpoint. Automatic model switching is intentionally out of scope.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


EFFORT_LEVELS = ("auto", "rapide", "approfondi")


@dataclass(frozen=True)
class ResolvedEffort:
    """Frozen effort resolution for one run."""

    requested: str  # auto|rapide|approfondi
    resolved: str  # rapide|approfondi|auto (auto may stay when no native knob)
    provider: str
    model: str
    supports_native: bool
    # Provider body fragments merged into stream/complete requests.
    wire: dict[str, Any] = field(default_factory=dict)
    # Human / UI metadata (never secrets).
    display: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "requested": self.requested,
            "resolved": self.resolved,
            "provider": self.provider,
            "model": self.model,
            "supports_native": self.supports_native,
            "wire_keys": sorted(self.wire.keys()),
            "display": dict(self.display),
        }


def _norm_effort(raw: str | None) -> str:
    level = (raw or "auto").strip().lower() or "auto"
    if level not in EFFORT_LEVELS:
        raise ValueError("effort must be auto|rapide|approfondi")
    return level


def _model_l(model: str) -> str:
    return (model or "").strip().lower()


def _openai_family(model: str) -> bool:
    m = _model_l(model)
    return any(
        tok in m
        for tok in (
            "o1",
            "o3",
            "o4",
            "gpt-5",
            "gpt-6",
            "gpt-4.1",
            "reasoning",
        )
    )


def _anthropic_thinking(model: str) -> bool:
    m = _model_l(model)
    return any(
        tok in m
        for tok in (
            "claude-3-7",
            "claude-4",
            "claude-sonnet-4",
            "claude-opus-4",
            "claude-haiku-4",
            "thinking",
        )
    )


def _gemini_thinking(model: str) -> bool:
    m = _model_l(model)
    # Gemini 2.5+ / 3.x expose thinkingConfig on GenerateContent.
    return ("gemini-2.5" in m) or ("gemini-3" in m) or ("thinking" in m)


def _resolve_auto(*, provider: str, model: str) -> str:
    """Auto: keep model; pick a mid effort when native thinking exists."""
    p = (provider or "").strip().lower()
    if p in {"openai", "azure-openai", "azure_openai"} and _openai_family(model):
        return "auto"  # maps to medium
    if p == "anthropic" and _anthropic_thinking(model):
        return "auto"
    if p in {"gemini", "google"} and _gemini_thinking(model):
        return "auto"
    # Plain chat models: Auto ≈ Rapide (no heavy thinking budget).
    return "rapide"


def resolve_effort(
    effort: str | None,
    *,
    provider: str,
    model: str,
) -> ResolvedEffort:
    requested = _norm_effort(effort)
    p = (provider or "").strip().lower()
    resolved = _resolve_auto(provider=p, model=model) if requested == "auto" else requested

    wire: dict[str, Any] = {}
    display: dict[str, Any] = {
        "requested": requested,
        "resolved": resolved,
        "label": {"auto": "Auto", "rapide": "Rapide", "approfondi": "Approfondi"}.get(
            requested, requested
        ),
    }
    supports = False

    if p in {"openai", "azure-openai", "azure_openai", "openai-compatible"}:
        supports, wire, extra = _map_openai(resolved, model=model, provider=p)
        display.update(extra)
    elif p == "anthropic":
        supports, wire, extra = _map_anthropic(resolved, model=model)
        display.update(extra)
    elif p in {"gemini", "google"}:
        supports, wire, extra = _map_gemini(resolved, model=model)
        display.update(extra)
    else:
        # Local / ollama / mistral / unknown: expose only qualified levels.
        supports = False
        display["note"] = "effort qualifié localement (pas de paramètre natif)"
        display["qualified_levels"] = ["auto", "rapide", "approfondi"]
        # Soft temperature hint only — adapters may ignore.
        if resolved == "rapide":
            wire = {"temperature_hint": 0.8}
        elif resolved == "approfondi":
            wire = {"temperature_hint": 0.3}

    return ResolvedEffort(
        requested=requested,
        resolved=resolved,
        provider=p,
        model=model,
        supports_native=supports,
        wire=wire,
        display=display,
    )


def _map_openai(
    resolved: str, *, model: str, provider: str
) -> tuple[bool, dict[str, Any], dict[str, Any]]:
    # Chat Completions / Responses: reasoning_effort when the model family supports it.
    if not _openai_family(model) and provider == "openai-compatible":
        # Compatible endpoints only get the knob if the model name looks reasoning-capable.
        return False, {}, {"openai_mode": "none"}
    if not _openai_family(model) and provider in {"openai", "azure-openai", "azure_openai"}:
        # Still send reasoning_effort for frontier chat when vendors accept/ignore it.
        # Prefer explicit mapping only for known families.
        effort_map = {"rapide": "low", "auto": "medium", "approfondi": "high"}
        # Non-reasoning GPT: no native effort — temperature hint only.
        if "gpt-4o" in _model_l(model) or "gpt-3.5" in _model_l(model):
            return (
                False,
                {"temperature_hint": 0.9 if resolved == "rapide" else 0.4},
                {"openai_mode": "temperature_hint"},
            )
        return (
            True,
            {"reasoning_effort": effort_map.get(resolved, "medium")},
            {"openai_mode": "reasoning_effort", "reasoning_effort": effort_map.get(resolved, "medium")},
        )
    effort_map = {"rapide": "low", "auto": "medium", "approfondi": "high"}
    reff = effort_map.get(resolved, "medium")
    return (
        True,
        {"reasoning_effort": reff},
        {"openai_mode": "reasoning_effort", "reasoning_effort": reff},
    )


def _map_anthropic(resolved: str, *, model: str) -> tuple[bool, dict[str, Any], dict[str, Any]]:
    budgets = {"rapide": 1_024, "auto": 8_000, "approfondi": 16_000}
    budget = budgets.get(resolved, 8_000)
    if _anthropic_thinking(model):
        # Extended thinking / adaptive budget for Claude 3.7+ / 4.x.
        return (
            True,
            {
                "thinking": {"type": "enabled", "budget_tokens": budget},
                # Newer Messages API also accepts output effort on some models.
                "output_effort": {"rapide": "low", "auto": "medium", "approfondi": "high"}.get(
                    resolved, "medium"
                ),
            },
            {"anthropic_mode": "thinking_budget", "budget_tokens": budget},
        )
    # Older Claude: no thinking block — soft temperature only.
    return (
        False,
        {"temperature_hint": 0.8 if resolved == "rapide" else 0.3},
        {"anthropic_mode": "temperature_hint"},
    )


def _map_gemini(resolved: str, *, model: str) -> tuple[bool, dict[str, Any], dict[str, Any]]:
    # Live GenerateContent rejects thinkingBudget=0 (HTTP 400 INVALID_ARGUMENT).
    # Rapide = omit thinkingConfig so the model answers without a forced budget.
    budgets = {"rapide": None, "auto": 2_048, "approfondi": 8_192}
    budget = budgets.get(resolved, 2_048)
    if budget is None:
        return (
            _gemini_thinking(model),
            {"temperature_hint": 0.8},
            {
                "gemini_mode": "omit_thinking",
                "thinkingBudget": None,
                "includeThoughts": False,
            },
        )
    include = budget > 0
    cfg = {
        "thinkingConfig": {
            "includeThoughts": include,
            "thinkingBudget": int(budget),
        }
    }
    # Attach thinkingConfig on GenerateContent; older models ignore unknown fields.
    native = _gemini_thinking(model) or include
    return (
        native,
        cfg,
        {
            "gemini_mode": "thinkingConfig",
            "thinkingBudget": budget,
            "includeThoughts": include,
        },
    )
