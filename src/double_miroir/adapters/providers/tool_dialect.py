"""Prepare tool payloads for the active provider pack dialect.

Single harness path: selecting a provider applies pack.tool_dialect here —
no manual dialect switch.
"""

from __future__ import annotations

import json
from typing import Any

from double_miroir.adapters.providers.base import CompatibilityPack, ToolCallDelta
from double_miroir.app.tools.wire import (
    assert_wire_roundtrip,
    correlation_report,
    from_wire_name,
    observation_for_model,
    to_wire_name,
)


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
        try:
            wire = assert_wire_roundtrip(name)
        except ValueError:
            continue  # illegal wire name — never offer to the model
        if dialect == "anthropic-tools":
            out.append(anthropic_tool(wire, description, parameters))
        elif dialect in {"gemini-tools", "google-tools"}:
            out.append(
                {
                    "name": wire,
                    "description": description,
                    "parameters": parameters or {"type": "object", "properties": {}},
                }
            )
        else:
            # openai-tools, mistral-tools, ollama-tools, generic → OpenAI wire
            out.append(openai_function_tool(wire, description, parameters))
    return out


def _observation_for_call(
    tc: ToolCallDelta,
    *,
    by_id: dict[str, dict[str, Any]],
    by_name_queues: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Bind one tool call to its observation by call id (not by tool name).

    Two parallel calls of the same tool must receive two distinct results.
    Falls back to FIFO per tool name only when ids are missing on both sides.
    """
    call_id = (tc.id or "").strip()
    if call_id and call_id in by_id:
        return by_id[call_id]
    queue = by_name_queues.get(tc.name) or []
    if queue:
        return queue.pop(0)
    return {"ok": False, "error": "missing observation", "tool": tc.name, "call_id": call_id}


def _index_observations(
    tool_calls: list[ToolCallDelta],
    observations: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    by_id: dict[str, dict[str, Any]] = {}
    by_name_queues: dict[str, list[dict[str, Any]]] = {}
    # Prefer explicit call_id / tool_call_id; also align positional when lengths match.
    for i, obs in enumerate(observations):
        cid = str(obs.get("call_id") or obs.get("tool_call_id") or "").strip()
        if not cid and i < len(tool_calls) and (tool_calls[i].id or "").strip():
            # Positional pairing when the executor forgot to stamp call_id.
            cid = str(tool_calls[i].id).strip()
        if cid:
            by_id[cid] = obs
            continue  # do not also queue by name — avoids double-binding
        name = str(obs.get("tool") or obs.get("name") or "")
        if name:
            by_name_queues.setdefault(name, []).append(obs)
    return by_id, by_name_queues


def continuation_after_tools(
    pack: CompatibilityPack,
    *,
    tool_calls: list[ToolCallDelta],
    observations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Assistant tool-call turn + tool results in the pack's continuation dialect.

    Providers require the correlated assistant tool-call message before tool
    results; omitting it breaks the next completion. Observations are matched
    by call id so two invocations of the same tool stay distinct.
    """
    dialect = pack.tool_dialect
    report = correlation_report(tool_calls, observations)
    by_id, by_name_queues = _index_observations(
        tool_calls, [observation_for_model(obs) for obs in observations]
    )
    # Duplicate call ids must not silently share one observation.
    if report["duplicate_call_ids"]:
        for dup in report["duplicate_call_ids"]:
            by_id[dup] = {
                "ok": False,
                "refused": True,
                "error": f"duplicate tool_call_id '{dup}'",
                "reason": "duplicate_tool_call_id",
                "tool": "?",
                "call_id": dup,
            }
    messages: list[dict[str, Any]] = []

    def _canonical_name(tc: ToolCallDelta) -> str:
        try:
            return from_wire_name(tc.name)
        except ValueError:
            return tc.name

    def _wire_name(tc: ToolCallDelta) -> str:
        try:
            return to_wire_name(_canonical_name(tc))
        except ValueError:
            return tc.name

    def _require_call_id(tc: ToolCallDelta) -> str:
        cid = (tc.id or "").strip()
        if not cid:
            return ""
        return cid

    if dialect == "anthropic-tools":
        content: list[dict[str, Any]] = []
        for tc in tool_calls:
            try:
                args = json.loads(tc.arguments or "{}")
            except json.JSONDecodeError:
                args = {"raw": tc.arguments}
            cid = _require_call_id(tc)
            content.append(
                {
                    "type": "tool_use",
                    "id": cid or f"missing:{_wire_name(tc)}",
                    "name": _wire_name(tc),
                    "input": args if isinstance(args, dict) else {"value": args},
                }
            )
        messages.append({"role": "assistant", "content": content, "layer": "assistant_tools"})
        for tc in tool_calls:
            cid = _require_call_id(tc)
            if not cid:
                obs = {
                    "ok": False,
                    "refused": True,
                    "error": "missing tool_call_id",
                    "reason": "missing_tool_call_id",
                    "tool": _canonical_name(tc),
                }
            else:
                obs = _observation_for_call(tc, by_id=by_id, by_name_queues=by_name_queues)
            messages.append(
                {
                    "role": "user",
                    "layer": "tool_result",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": cid or f"missing:{_wire_name(tc)}",
                            "content": json.dumps(obs, ensure_ascii=False, default=str),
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
                    "name": _wire_name(tc),
                    "args": args if isinstance(args, dict) else {"value": args},
                }
            }
            sig = (tc.thought_signature or "").strip()
            if not sig and tc.id and tc.id.startswith("sig:"):
                sig = tc.id[4:]
            if sig:
                part["thoughtSignature"] = sig
            model_parts.append(part)
        messages.append(
            {"role": "model", "parts": model_parts, "layer": "assistant_tools"}
        )
        fn_parts: list[dict[str, Any]] = []
        for tc in tool_calls:
            cid = _require_call_id(tc)
            if not cid:
                obs = {
                    "ok": False,
                    "refused": True,
                    "error": "missing tool_call_id",
                    "reason": "missing_tool_call_id",
                    "tool": _canonical_name(tc),
                }
            else:
                obs = _observation_for_call(tc, by_id=by_id, by_name_queues=by_name_queues)
            fn_parts.append(
                {
                    "functionResponse": {
                        "name": _wire_name(tc),
                        "response": obs,
                        # Echo call id for local correlation (ignored by Gemini wire).
                        "id": cid or f"missing:{_wire_name(tc)}",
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
                    "id": _require_call_id(tc) or f"missing:{_wire_name(tc)}",
                    "type": "function",
                    "function": {
                        "name": _wire_name(tc),
                        "arguments": tc.arguments or "{}",
                    },
                }
                for tc in tool_calls
            ],
        }
    )
    for tc in tool_calls:
        cid = _require_call_id(tc)
        if not cid:
            obs = {
                "ok": False,
                "refused": True,
                "error": "missing tool_call_id",
                "reason": "missing_tool_call_id",
                "tool": _canonical_name(tc),
            }
        else:
            obs = _observation_for_call(tc, by_id=by_id, by_name_queues=by_name_queues)
        messages.append(
            {
                "role": "tool",
                "name": _wire_name(tc),
                "tool_call_id": cid or f"missing:{_wire_name(tc)}",
                "layer": "tool_result",
                "content": json.dumps(obs, ensure_ascii=False, default=str),
            }
        )
    return messages
