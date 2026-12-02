"""Prepare tool payloads for the active provider pack dialect.

Single harness path: selecting a provider applies pack.tool_dialect here —
no manual dialect switch.
"""

from __future__ import annotations

import json
from typing import Any

from double_miroir.adapters.providers.base import CompatibilityPack, ToolCallDelta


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
        elif dialect in {"gemini-tools", "google-tools"}:
            out.append(
                {
                    "name": name,
                    "description": description,
                    "parameters": parameters or {"type": "object", "properties": {}},
                }
            )
        else:
            # openai-tools, mistral-tools, ollama-tools, generic → OpenAI wire
            out.append(openai_function_tool(name, description, parameters))
    return out


def continuation_after_tools(
    pack: CompatibilityPack,
    *,
    tool_calls: list[ToolCallDelta],
    observations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Assistant tool-call turn + tool results in the pack's continuation dialect.

    Providers require the correlated assistant tool-call message before tool
    results; omitting it breaks the next completion.
    """
    dialect = pack.tool_dialect
    obs_by_name = {str(o.get("tool") or ""): o for o in observations}
    messages: list[dict[str, Any]] = []

    if dialect == "anthropic-tools":
        content: list[dict[str, Any]] = []
        for tc in tool_calls:
            try:
                args = json.loads(tc.arguments or "{}")
            except json.JSONDecodeError:
                args = {"raw": tc.arguments}
            content.append(
                {
                    "type": "tool_use",
                    "id": tc.id or tc.name,
                    "name": tc.name,
                    "input": args if isinstance(args, dict) else {"value": args},
                }
            )
        messages.append({"role": "assistant", "content": content, "layer": "assistant_tools"})
        for tc in tool_calls:
            obs = obs_by_name.get(tc.name) or {"ok": False, "error": "missing observation"}
            messages.append(
                {
                    "role": "user",
                    "layer": "tool_result",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": tc.id or tc.name,
                            "content": json.dumps(obs, ensure_ascii=False, default=str)[:4000],
                        }
                    ],
                }
            )
        return messages

    if dialect in {"gemini-tools", "google-tools"}:
        model_parts: list[dict[str, Any]] = []
        for tc in tool_calls:
            try:
                args = json.loads(tc.arguments or "{}")
            except json.JSONDecodeError:
                args = {"raw": tc.arguments}
            part: dict[str, Any] = {
                "functionCall": {
                    "name": tc.name,
                    "args": args if isinstance(args, dict) else {"value": args},
                }
            }
            # Preserve optional thought signature when adapters stash it on id.
            if tc.id and tc.id != tc.name and tc.id.startswith("sig:"):
                part["thoughtSignature"] = tc.id[4:]
            model_parts.append(part)
        messages.append(
            {"role": "model", "parts": model_parts, "layer": "assistant_tools"}
        )
        fn_parts: list[dict[str, Any]] = []
        for tc in tool_calls:
            obs = obs_by_name.get(tc.name) or {"ok": False, "error": "missing observation"}
            fn_parts.append(
                {
                    "functionResponse": {
                        "name": tc.name,
                        "response": obs,
                    }
                }
            )
        messages.append({"role": "user", "parts": fn_parts, "layer": "tool_result"})
        return messages

    # OpenAI-shaped (openai / mistral / ollama / openai-compatible / generic)
    messages.append(
        {
            "role": "assistant",
            "content": "",
            "layer": "assistant_tools",
            "tool_calls": [
                {
                    "id": tc.id or f"call_{tc.name}",
                    "type": "function",
                    "function": {
                        "name": tc.name,
                        "arguments": tc.arguments or "{}",
                    },
                }
                for tc in tool_calls
            ],
        }
    )
    for tc in tool_calls:
        obs = obs_by_name.get(tc.name) or {"ok": False, "error": "missing observation"}
        messages.append(
            {
                "role": "tool",
                "name": tc.name,
                "tool_call_id": tc.id or f"call_{tc.name}",
                "layer": "tool_result",
                "content": json.dumps(obs, ensure_ascii=False, default=str)[:4000],
            }
        )
    return messages
