"""Normalize provider finish / stop reasons to a stable vocabulary.

Canonical values:
  stop | tool_calls | length | refusal | interrupted | error
"""

from __future__ import annotations


CANONICAL = frozenset(
    {"stop", "tool_calls", "length", "refusal", "interrupted", "error"}
)


def normalize_finish_reason(
    raw: str | None,
    *,
    provider: str = "",
    has_tool_calls: bool = False,
) -> str:
    """Map vendor stop/finish enums onto the harness vocabulary."""
    if has_tool_calls:
        return "tool_calls"
    text = (raw or "").strip()
    if not text:
        return "stop"
    if text in CANONICAL:
        return text

    key = text.upper().replace("-", "_").replace(" ", "_")
    p = (provider or "").strip().lower()

    # OpenAI / compatible
    openai_map = {
        "STOP": "stop",
        "TOOL_CALLS": "tool_calls",
        "FUNCTION_CALL": "tool_calls",
        "LENGTH": "length",
        "MAX_TOKENS": "length",
        "CONTENT_FILTER": "refusal",
        "CONTENT_FILTERED": "refusal",
        "NULL": "stop",
    }
    # Anthropic stop_reason
    anthropic_map = {
        "END_TURN": "stop",
        "TOOL_USE": "tool_calls",
        "MAX_TOKENS": "length",
        "STOP_SEQUENCE": "stop",
        "REFUSAL": "refusal",
        "PAUSE_TURN": "interrupted",
    }
    # Gemini finishReason
    gemini_map = {
        "STOP": "stop",
        "MAX_TOKENS": "length",
        "SAFETY": "refusal",
        "RECITATION": "refusal",
        "OTHER": "stop",
        "BLOCKLIST": "refusal",
        "PROHIBITED_CONTENT": "refusal",
        "SPII": "refusal",
        "MALFORMED_FUNCTION_CALL": "error",
        "FINISH_REASON_UNSPECIFIED": "stop",
    }

    if p in {"anthropic"}:
        table = {**openai_map, **anthropic_map}
    elif p in {"gemini", "google"}:
        table = {**openai_map, **gemini_map}
    else:
        table = {**openai_map, **anthropic_map, **gemini_map}

    return table.get(key, "stop")
