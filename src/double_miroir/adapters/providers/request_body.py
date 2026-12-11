"""Prepare / measure / hash the provider request body (no secrets).

Budget truth = the dialect wire representation actually sent (messages,
tools schemas, roles, images, tool results, envelopes) — not internal
``len(content)//4`` alone.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Sequence


SECRET_KEYS = frozenset(
    {
        "api_key",
        "authorization",
        "Authorization",
        "x-api-key",
        "token",
        "secret",
        "password",
        "access_token",
        "refresh_token",
    }
)


@dataclass(frozen=True)
class BodyBreakdown:
    """Character accounting for one prepared body."""

    content_chars: int = 0
    role_chars: int = 0
    tools_chars: int = 0
    image_chars: int = 0
    tool_result_chars: int = 0
    envelope_chars: int = 0
    schema_chars: int = 0
    cache_chars: int = 0
    effort_chars: int = 0
    message_count: int = 0
    tool_def_count: int = 0
    image_count: int = 0
    tool_result_count: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "content_chars": self.content_chars,
            "role_chars": self.role_chars,
            "tools_chars": self.tools_chars,
            "schema_chars": self.schema_chars or self.tools_chars,
            "image_chars": self.image_chars,
            "tool_result_chars": self.tool_result_chars,
            "envelope_chars": self.envelope_chars,
            "cache_chars": self.cache_chars,
            "effort_chars": self.effort_chars,
            "message_count": self.message_count,
            "tool_def_count": self.tool_def_count,
            "image_count": self.image_count,
            "tool_result_count": self.tool_result_count,
            "total_chars": (
                self.content_chars
                + self.role_chars
                + self.tools_chars
                + self.image_chars
                + self.tool_result_chars
                + self.envelope_chars
            ),
        }


@dataclass
class PreparedRequestBody:
    """Measurable provider body without secrets — same octets used at send."""

    dialect: str
    provider: str
    model: str
    messages_wire: list[dict[str, Any]]
    tools_wire: list[dict[str, Any]] | None = None
    envelope: dict[str, Any] = field(default_factory=dict)
    native_system: Any = None
    body_bytes: bytes = b""
    body_hash: str = ""
    body_chars: int = 0
    tokens_est: int = 0
    breakdown: BodyBreakdown = field(default_factory=BodyBreakdown)
    measure_quality: str = "conservative_chars_div4"

    def as_public_dict(self) -> dict[str, Any]:
        """Manifest-safe snapshot (no message contents / no secrets)."""
        return {
            "dialect": self.dialect,
            "provider": self.provider,
            "model": self.model,
            "body_hash": self.body_hash,
            "body_chars": self.body_chars,
            "tokens_est": self.tokens_est,
            "measure_quality": self.measure_quality,
            "breakdown": self.breakdown.as_dict(),
            "tool_def_count": len(self.tools_wire or []),
            "message_count": len(self.messages_wire),
            "envelope_keys": sorted(self.envelope.keys()),
            "effective_reasoning_effort": self.envelope.get("reasoning_effort"),
            "kind": self.envelope.get("kind"),
            "has_system": bool(self.native_system),
        }


def _strip_secrets(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: ("[redacted]" if k in SECRET_KEYS else _strip_secrets(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_strip_secrets(x) for x in obj]
    return obj


def _canonical_bytes(payload: Any) -> bytes:
    return json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    ).encode("utf-8")


def _content_stats(content: Any) -> tuple[int, int, int, int]:
    """Return (text_chars, image_chars, image_count, tool_result_chars)."""
    if content is None:
        return 0, 0, 0, 0
    if isinstance(content, str):
        return len(content), 0, 0, 0
    if isinstance(content, list):
        text = 0
        images = 0
        n_img = 0
        tool_res = 0
        for item in content:
            if not isinstance(item, dict):
                text += len(str(item))
                continue
            kind = str(item.get("type") or "")
            if kind in {"image_url", "image"} or "image_url" in item or "inline_data" in item:
                n_img += 1
                # Conservative: count full serialized image part (base64 dominates).
                images += len(_canonical_bytes(item))
            elif kind == "tool_result" or "tool_use_id" in item:
                tool_res += len(_canonical_bytes(item))
            elif kind == "text" or "text" in item:
                text += len(str(item.get("text") or ""))
            else:
                text += len(_canonical_bytes(item))
        return text, images, n_img, tool_res
    return len(str(content)), 0, 0, 0


def flatten_openai_messages(messages: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Map internal role/layer dicts to OpenAI-shaped chat messages."""
    out: list[dict[str, Any]] = []
    for msg in messages:
        role = str(msg.get("role") or "user")
        # Data parts are never system authority — wire as user (or tool).
        layer = str(msg.get("layer") or "")
        if role == "system" and layer in {
            "data",
            "evidence",
            "memory",
            "artifacts",
            "tool_result",
        }:
            role = "user"
        if role not in {"system", "user", "assistant", "tool"}:
            role = "user"
        item: dict[str, Any] = {"role": role, "content": msg.get("content", "")}
        if msg.get("tool_call_id"):
            item["tool_call_id"] = msg["tool_call_id"]
        if msg.get("name"):
            item["name"] = msg["name"]
        if msg.get("tool_calls"):
            item["tool_calls"] = msg["tool_calls"]
        # Preserve multimodal / Gemini-style parts when present.
        if msg.get("parts") is not None and not item.get("content"):
            item["content"] = msg["parts"]
        out.append(item)
    return out


def encode_native_wire(
    dialect: str,
    messages: Sequence[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    *,
    cache_prefix: bool = False,
) -> dict[str, Any]:
    """Dialect-native message/tools envelope used for measure *and* send truth.

    OpenAI-shaped packs keep chat messages. Anthropic / Gemini reuse the same
    converters as the HTTP adapters so budget never diverges from the wire.
    """
    dialect_l = (dialect or "openai-tools").lower()
    msgs = list(messages)
    if dialect_l.startswith("anthropic"):
        from double_miroir.adapters.providers.anthropic import (
            _normalize_anthropic_tools,
            _to_anthropic_messages,
        )

        system, anth_messages = _to_anthropic_messages(msgs, cache_prefix=cache_prefix)
        return {
            "kind": "anthropic",
            "system": system,
            "messages": anth_messages,
            "tools": _normalize_anthropic_tools(tools),
        }
    if dialect_l.startswith("gemini") or dialect_l.startswith("google"):
        from double_miroir.adapters.providers.gemini import _to_gemini_contents

        system, contents = _to_gemini_contents(msgs)
        decls: list[dict[str, Any]] = []
        for tool in tools or []:
            if tool.get("type") == "function":
                fn = tool.get("function") or {}
                decls.append(
                    {
                        "name": fn.get("name"),
                        "description": fn.get("description") or "",
                        "parameters": fn.get("parameters")
                        or {"type": "object", "properties": {}},
                    }
                )
            elif tool.get("name"):
                decls.append(
                    {
                        "name": tool.get("name"),
                        "description": tool.get("description") or "",
                        "parameters": tool.get("parameters")
                        or tool.get("input_schema")
                        or {"type": "object", "properties": {}},
                    }
                )
        return {
            "kind": "gemini",
            "system": system,
            "messages": contents,
            "tools": decls,
        }
    return {
        "kind": "openai",
        "system": None,
        "messages": flatten_openai_messages(msgs),
        "tools": list(tools) if tools else [],
    }


def estimate_tokens_conservative(
    *,
    body_chars: int,
    image_chars: int,
    image_count: int,
) -> int:
    """Conservative token estimate — prefer overcount near window limits.

    Text: ~4 chars / token. Images: base64 is dense; use half-char rate plus
    a fixed tile floor so vision payloads are not undercounted.
    """
    non_image = max(0, body_chars - image_chars)
    text_tokens = max(0, (non_image + 3) // 4)
    image_tokens = 0
    if image_count or image_chars:
        # Aggressive: treat image payload as denser than text.
        image_tokens = max(image_count * 170, (image_chars + 1) // 2)
    return max(1, text_tokens + image_tokens)


def prepare_request_body(
    *,
    dialect: str,
    provider: str,
    model: str,
    messages: Sequence[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
    tool_choice: str | dict[str, Any] | None = None,
    options: dict[str, Any] | None = None,
    stream: bool = True,
) -> PreparedRequestBody:
    """Build the measurable dialect-native body (no API keys / secrets).

    One assembly: encode → measure → hash. Adapters must send the same octets
    (or an equivalent body whose hash matches via ``assert_send_matches_prepared``).
    """
    dialect_l = (dialect or "openai-tools").lower()
    clean_opts: dict[str, Any] = {}
    if options:
        clean_opts = {
            k: v
            for k, v in _strip_secrets(dict(options)).items()
            if k not in SECRET_KEYS
        }
    from double_miroir.adapters.providers.native_controls import effective_tool_options
    clean_opts = effective_tool_options(provider, model, tools, clean_opts)
    use_cache = bool(clean_opts.get("cache_prefix"))
    native = encode_native_wire(
        dialect_l, messages, tools, cache_prefix=use_cache
    )
    messages_wire = list(native["messages"] or [])
    tools_wire = list(native["tools"] or []) or None

    content_chars = 0
    role_chars = 0
    image_chars = 0
    tool_result_chars = 0
    image_count = 0
    tool_result_count = 0
    for msg in messages_wire:
        role_chars += len(str(msg.get("role") or ""))
        if msg.get("name"):
            role_chars += len(str(msg["name"]))
        if msg.get("tool_call_id"):
            role_chars += len(str(msg["tool_call_id"]))
        if msg.get("tool_calls"):
            blob = _canonical_bytes(msg["tool_calls"])
            tool_result_chars += len(blob)  # assistant tool-call envelope
            tool_result_count += len(msg["tool_calls"] or [])
        # OpenAI content / Anthropic content blocks / Gemini parts.
        payload = msg.get("content")
        if payload is None and msg.get("parts") is not None:
            payload = msg.get("parts")
        t, imgs, n_img, tr = _content_stats(payload)
        content_chars += t
        image_chars += imgs
        image_count += n_img
        tool_result_chars += tr
        if tr:
            tool_result_count += 1
        if str(msg.get("role")) == "tool":
            tool_result_chars += t
            tool_result_count += 1
            content_chars -= t  # counted under tool_result

    tools_chars = len(_canonical_bytes(tools_wire)) if tools_wire else 0
    schema_chars = tools_chars
    system_blob = native.get("system")
    system_chars = len(_canonical_bytes(system_blob)) if system_blob else 0
    content_chars += system_chars

    envelope: dict[str, Any] = {
        "model": model,
        "stream": bool(stream),
        "kind": native.get("kind") or "openai",
    }
    if provider == "allmodels":
        from double_miroir.adapters.providers.allmodels import routing_body
        envelope.update(routing_body(model))
    if max_tokens is not None:
        # Native field names kept beside generic max_tokens for measurement.
        envelope["max_tokens"] = int(max_tokens)
        if provider == "openai":
            from double_miroir.adapters.providers.packs import _openai_reasoning_capable
            if _openai_reasoning_capable(model):
                envelope["max_completion_tokens"] = int(max_tokens)
        if (native.get("kind") or "") == "gemini":
            envelope["maxOutputTokens"] = int(max_tokens)
    has_thinking = bool(clean_opts.get("thinking") or clean_opts.get("reasoning_effort"))
    anthropic_sampling = native.get("kind") == "anthropic" and "top_p" in clean_opts
    omit_native_temperature = False
    if provider == "openai":
        from double_miroir.adapters.providers.packs import _openai_reasoning_capable
        omit_native_temperature = _openai_reasoning_capable(model)
    if temperature is not None and not has_thinking and not anthropic_sampling and not omit_native_temperature:
        envelope["temperature"] = float(temperature)
    if tools_wire:
        envelope["tools"] = True  # flag only in envelope meta; full tools counted apart
        envelope["tool_choice"] = tool_choice or "auto"
    if system_blob:
        envelope["has_system"] = True
    cache_chars = 0
    effort_chars = 0
    if use_cache or (isinstance(system_blob, list) and any(
        isinstance(b, dict) and b.get("cache_control") for b in system_blob
    )):
        envelope["cache_prefix"] = True
        cache_chars = system_chars
    if clean_opts.get("reasoning_effort"):
        envelope["reasoning_effort"] = clean_opts["reasoning_effort"]
        effort_chars += len(_canonical_bytes(clean_opts["reasoning_effort"]))
    for key in ("thinking", "budget_tokens", "reasoning", "thinkingConfig"):
        if key in clean_opts:
            envelope[key] = clean_opts[key]
            effort_chars += len(_canonical_bytes(clean_opts[key]))

    from double_miroir.adapters.providers.native_controls import native_sampling_wire
    envelope.update(native_sampling_wire(dialect_l, clean_opts))

    # Measurable payload = native messages + tools + envelope scalars (no secrets).
    measurable = {
        "dialect": dialect_l,
        "provider": provider,
        "envelope": envelope,
        "system": system_blob,
        "messages": messages_wire,
        "tools": tools_wire or [],
    }
    body_bytes = _canonical_bytes(measurable)
    envelope_chars = len(_canonical_bytes(envelope))
    body_chars = len(body_bytes)
    breakdown = BodyBreakdown(
        content_chars=max(0, content_chars),
        role_chars=role_chars,
        tools_chars=tools_chars,
        schema_chars=schema_chars,
        image_chars=image_chars,
        tool_result_chars=tool_result_chars,
        envelope_chars=envelope_chars,
        cache_chars=cache_chars,
        effort_chars=effort_chars,
        message_count=len(messages_wire),
        tool_def_count=len(tools_wire or []),
        image_count=image_count,
        tool_result_count=tool_result_count,
    )
    tokens_est = estimate_tokens_conservative(
        body_chars=body_chars,
        image_chars=image_chars,
        image_count=image_count,
    )
    body_hash = hashlib.sha256(body_bytes).hexdigest()[:32]
    return PreparedRequestBody(
        dialect=dialect_l,
        provider=provider,
        model=model,
        messages_wire=messages_wire,
        tools_wire=tools_wire,
        envelope=envelope,
        native_system=system_blob,
        body_bytes=body_bytes,
        body_hash=body_hash,
        body_chars=body_chars,
        tokens_est=tokens_est,
        breakdown=breakdown,
        measure_quality="conservative_chars_div4",
    )


def assert_send_matches_prepared(
    prepared: PreparedRequestBody,
    *,
    messages: Sequence[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    model: str,
    max_tokens: int | None = None,
    temperature: float | None = None,
    tool_choice: str | dict[str, Any] | None = None,
    options: dict[str, Any] | None = None,
    stream: bool = True,
) -> str:
    """Re-prepare at send time; return hash (must equal prepared.body_hash)."""
    again = prepare_request_body(
        dialect=prepared.dialect,
        provider=prepared.provider,
        model=model,
        messages=messages,
        tools=tools,
        max_tokens=max_tokens,
        temperature=temperature,
        tool_choice=tool_choice,
        options=options,
        stream=stream,
    )
    if again.body_hash != prepared.body_hash:
        raise ValueError(
            f"provider body drift: prepared={prepared.body_hash} send={again.body_hash}"
        )
    return again.body_hash
