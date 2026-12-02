"""Production-required live providers — status + clear missing-key errors."""

from __future__ import annotations

import os
from dataclasses import dataclass

from double_miroir.adapters.providers.packs import REQUIRED_ENV, REQUIRED_LIVE_PROVIDERS


@dataclass(frozen=True)
class ProviderRequirementStatus:
    provider: str
    required: bool
    registered: bool
    env_vars: tuple[str, ...]
    missing_env: tuple[str, ...]
    ready: bool
    message: str


def _env_present(name: str) -> bool:
    return bool((os.environ.get(name) or "").strip())


def missing_env_for(provider: str) -> tuple[str, ...]:
    return tuple(v for v in REQUIRED_ENV.get(provider, ()) if not _env_present(v))


def describe_missing(provider: str) -> str:
    missing = missing_env_for(provider)
    if not missing:
        return ""
    joined = ", ".join(missing)
    hints = {
        "openai": "Définir OPENAI_API_KEY (optionnel: OPENAI_MODEL, OPENAI_BASE_URL).",
        "anthropic": "Définir ANTHROPIC_API_KEY (optionnel: ANTHROPIC_MODEL).",
        "mistral": "Définir MISTRAL_API_KEY (optionnel: MISTRAL_MODEL, MISTRAL_BASE_URL).",
        "openai-compatible": (
            "Définir OPENAI_COMPAT_BASE_URL et OPENAI_COMPAT_API_KEY "
            "(optionnel: OPENAI_COMPAT_MODEL)."
        ),
    }
    return (
        f"Provider live obligatoire « {provider} » non prêt — variables manquantes: {joined}. "
        + hints.get(provider, f"Renseigner: {joined}.")
    )


def status_for(provider: str, *, registered: bool) -> ProviderRequirementStatus:
    env_vars = REQUIRED_ENV.get(provider, ())
    missing = missing_env_for(provider)
    required = provider in REQUIRED_LIVE_PROVIDERS
    ready = registered and not missing
    if ready:
        message = f"{provider} prêt (pack auto au choix du provider)."
    elif missing:
        message = describe_missing(provider)
    elif not registered:
        message = (
            f"Provider « {provider} » non enregistré — "
            "vérifier les variables d'environnement puis redémarrer."
        )
    else:
        message = f"{provider}: état inconnu"
    return ProviderRequirementStatus(
        provider=provider,
        required=required,
        registered=registered,
        env_vars=env_vars,
        missing_env=missing,
        ready=ready,
        message=message,
    )


def required_statuses(*, registered: set[str]) -> list[ProviderRequirementStatus]:
    return [status_for(name, registered=name in registered) for name in REQUIRED_LIVE_PROVIDERS]


def production_errors(*, registered: set[str]) -> list[str]:
    """Human-readable errors when DM_PRODUCTION / require-live is on."""
    return [s.message for s in required_statuses(registered=registered) if not s.ready]


def require_production_ready(*, registered: set[str]) -> None:
    """Raise RuntimeError with clear multi-line message if required providers missing."""
    errors = production_errors(registered=registered)
    if not errors:
        return
    raise RuntimeError(
        "Setup production incomplet — providers live obligatoires manquants:\n"
        + "\n".join(f"  - {e}" for e in errors)
    )


def production_mode_enabled() -> bool:
    raw = (os.environ.get("DM_PRODUCTION") or os.environ.get("DM_REQUIRE_LIVE_PROVIDERS") or "").strip()
    return raw.lower() in {"1", "true", "yes", "on"}
