"""Wire-option contract per provider pack (Partie II §9.4).

Unsupported options are either omitted (soft transport defaults) or refused
explicitly when the caller requested a native knob the endpoint cannot honour.
"""

from __future__ import annotations

from typing import Any

from double_miroir.adapters.providers.base import CompatibilityPack, ProviderCapabilities
from double_miroir.adapters.providers.errors import ProviderError

# Soft hints never go on the wire as-is; adapters may map them locally.
SOFT_OPTION_KEYS = frozenset({"temperature_hint", "strict_options", "cache_prefix"})

# Native knobs that must be refused when the pack does not advertise support.
NATIVE_OPTION_KEYS = frozenset(
    {
        "reasoning_effort",
        "thinking",
        "thinkingConfig",
        "budget_tokens",
        "reasoning",
        "output_effort",
    }
)


class UnsupportedOptionError(ProviderError):
    """Caller requested a wire option the pack/endpoint cannot honour."""

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        option: str = "",
    ) -> None:
        super().__init__(
            message,
            provider=provider,
            status_code=None,
            retryable=False,
            code="unsupported_option",
        )
        self.option = option


def supports_flag(caps: ProviderCapabilities, name: str) -> bool:
    return bool(getattr(caps, name, False))


def filter_request_options(
    pack: CompatibilityPack,
    options: dict[str, Any] | None,
    *,
    refuse_unsupported: bool | None = None,
) -> dict[str, Any]:
    """Return options safe to honour for this pack.

    Soft transport defaults are stripped silently when unsupported.
    Explicit native knobs raise ``UnsupportedOptionError`` unless
    ``refuse_unsupported=False`` (or ``options["strict_options"]=False``).
    """
    opts = dict(options or {})
    caps = pack.capabilities
    strict = (
        bool(refuse_unsupported)
        if refuse_unsupported is not None
        else bool(opts.get("strict_options", True))
    )
    out: dict[str, Any] = {}
    from double_miroir.adapters.providers.native_controls import SAMPLING_FIELDS, validate_native
    sampling = {k: v for k, v in opts.items() if k in SAMPLING_FIELDS}
    if sampling:
        try:
            validate_native(pack, sampling)
        except Exception as exc:
            raise UnsupportedOptionError(str(exc), provider=pack.provider) from exc
    for key, value in opts.items():
        if key in SOFT_OPTION_KEYS:
            out[key] = value
            continue
        if key == "reasoning_effort":
            if supports_flag(caps, "supports_reasoning_effort"):
                out[key] = value
            elif strict:
                raise UnsupportedOptionError(
                    f"{pack.provider}/{pack.model} refuse reasoning_effort",
                    provider=pack.provider,
                    option=key,
                )
            continue
        if key in {"thinking", "budget_tokens", "output_effort"}:
            if supports_flag(caps, "supports_thinking"):
                out[key] = value
            elif strict:
                raise UnsupportedOptionError(
                    f"{pack.provider}/{pack.model} refuse {key}",
                    provider=pack.provider,
                    option=key,
                )
            continue
        if key == "thinkingConfig":
            if supports_flag(caps, "supports_thinking"):
                out[key] = value
            elif strict:
                raise UnsupportedOptionError(
                    f"{pack.provider}/{pack.model} refuse thinkingConfig",
                    provider=pack.provider,
                    option=key,
                )
            continue
        if key == "reasoning":
            if supports_flag(caps, "supports_reasoning_effort") or supports_flag(
                caps, "supports_thinking"
            ):
                out[key] = value
            elif strict:
                raise UnsupportedOptionError(
                    f"{pack.provider}/{pack.model} refuse reasoning",
                    provider=pack.provider,
                    option=key,
                )
            continue
        # Unknown keys: keep soft (adapters ignore) unless they look native.
        if key in NATIVE_OPTION_KEYS and strict:
            raise UnsupportedOptionError(
                f"{pack.provider}/{pack.model} refuse {key}",
                provider=pack.provider,
                option=key,
            )
        out[key] = value
    return out


def max_tokens_wire_key(caps: ProviderCapabilities) -> str:
    field = getattr(caps, "max_tokens_field", None) or "max_tokens"
    return str(field)


def should_send_temperature(caps: ProviderCapabilities, *, has_thinking: bool) -> bool:
    if has_thinking:
        return False
    return bool(getattr(caps, "supports_temperature", True))


def should_send_stream_options(caps: ProviderCapabilities) -> bool:
    return bool(getattr(caps, "supports_stream_options", False))


def should_send_parallel_tool_calls(caps: ProviderCapabilities) -> bool:
    return bool(getattr(caps, "supports_parallel_tool_calls", True))
