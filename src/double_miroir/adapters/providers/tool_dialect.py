"""Prepare tool payloads for the active provider pack dialect.

Single harness path: selecting a provider applies pack.tool_dialect here —
no manual dialect switch.
"""

from __future__ import annotations

from typing import Any

from double_miroir.adapters.providers.base import CompatibilityPack


def openai_function_tool(name: str, description: str, parameters: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": parameters,
        },
    }


def anthropic_tool(name: str, description: str, parameters: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "input_schema": parameters or {"type": "object", "properties": {}},
    }


def prepare_tools_for_pack(
    pack: CompatibilityPack,
    tools: list[tuple[str, str, dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Convert (name, description, parameters) tuples to the pack's tool dialect.

    OpenAI / Mistral / Ollama / openai-compatible → openai function tools.
    Anthropic → Messages API tool definitions.
    Unsupported tool names (not in pack.supported_tools) are dropped.
    """
    if not pack.capabilities.tools:
        return []
    allowed = set(pack.supported_tools) if pack.supported_tools else None
    out: list[dict[str, Any]] = []
    dialect = pack.tool_dialect
    for name, description, parameters in tools:
        if allowed is not None and name not in allowed:
            continue
        if dialect == "anthropic-tools":
            out.append(anthropic_tool(name, description, parameters))
        else:
            # openai-tools, mistral-tools, ollama-tools, generic → OpenAI wire
            out.append(openai_function_tool(name, description, parameters))
    return out
