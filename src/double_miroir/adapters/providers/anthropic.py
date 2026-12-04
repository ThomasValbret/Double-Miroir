"""Anthropic Messages API adapter — normalized to StreamChunk / CompletionResult."""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import httpx

from double_miroir.adapters.providers.base import (
    CompatibilityPack,
    CompletionRequest,
    CompletionResult,
    StreamChunk,
    ToolCallDelta,
)
from double_miroir.adapters.providers.errors import (
    ProviderError,
    ProviderTimeoutError,
    map_http_error,
)
from double_miroir.adapters.providers.finish import normalize_finish_reason
from double_miroir.adapters.providers.request_body import prepare_request_body
from double_miroir.adapters.providers.wire_options import (
    filter_request_options,
    should_send_temperature,
)


def _openai_image_to_anthropic(item: dict[str, Any]) -> dict[str, Any] | None:
    """Convert OpenAI image_url / data-URL part → Anthropic image block."""
    url = ""
    if isinstance(item.get("image_url"), dict):
        url = str(item["image_url"].get("url") or "")
    elif item.get("type") == "image" and item.get("source"):
        return item  # already anthropic-shaped
    else:
        url = str(item.get("url") or "")
    if not url:
        return None
    if url.startswith("data:") and ";base64," in url:
        header, b64 = url.split(";base64,", 1)
        mime = header[5:] if header.startswith("data:") else "image/png"
        return {
            "type": "image",
            "source": {"type": "base64", "media_type": mime or "image/png", "data": b64},
        }
    # Remote URLs not inlined — leave a text note rather than a silent drop.
    return {"type": "text", "text": f"[image_url omitted:{url[:96]}]"}


def _normalize_anthropic_content(content: Any) -> Any:
    """String passthrough; multimodal OpenAI list → Anthropic content blocks."""
    if not isinstance(content, list):
        return content
    blocks: list[dict[str, Any]] = []
    for item in content:
        if not isinstance(item, dict):
            blocks.append({"type": "text", "text": str(item)})
            continue
        kind = str(item.get("type") or "")
        if kind == "text" or ("text" in item and kind not in {"image_url", "image"}):
            blocks.append({"type": "text", "text": str(item.get("text") or "")})
            continue
        if kind in {"image_url", "image"}:
            converted = _openai_image_to_anthropic(item)
            if converted:
                blocks.append(converted)
            continue
        if kind == "tool_result":
            blocks.append(item)
            continue
        blocks.append({"type": "text", "text": str(item)})
    return blocks or [{"type": "text", "text": ""}]


# Variable layers must not sit under Anthropic cache_control (busts the prefix).
_VARIABLE_SYSTEM_LAYERS = frozenset(
    {"memory", "compaction", "corpus", "data", "evidence", "artifacts", "current"}
)


def _system_text(content: Any) -> str:
    if isinstance(content, list):
        return " ".join(
            str(p.get("text") or "") for p in content if isinstance(p, dict)
        )
    return str(content)


def _to_anthropic_messages(
    messages: list[dict[str, str]],
    *,
    cache_prefix: bool = False,
) -> tuple[str | list[dict[str, Any]], list[dict[str, Any]]]:
    stable_parts: list[str] = []
    variable_parts: list[str] = []
    out: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role") or "user"
        content = msg.get("content", "")
        if role == "system":
            text = _system_text(content).strip()
            if not text:
                continue
            layer = str(msg.get("layer") or "system")
            if layer in _VARIABLE_SYSTEM_LAYERS:
                variable_parts.append(text)
            else:
                stable_parts.append(text)
            continue
        if role == "tool":
            out.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": msg.get("tool_call_id") or "tool",
                            "content": content if isinstance(content, str) else str(content),
                        }
                    ],
                }
            )
            continue
        normalized = _normalize_anthropic_content(content)
        if role == "assistant":
            out.append({"role": "assistant", "content": normalized})
        else:
            out.append({"role": "user", "content": normalized})
    if not stable_parts and not variable_parts:
        return "", out
    # Étape 8: cache_control only on the real stable prefix (policy/tools), never
    # on variable memory/corpus/compaction which would invalidate the cache.
    if cache_prefix and stable_parts:
        blocks: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": "\n\n".join(stable_parts),
                "cache_control": {"type": "ephemeral"},
            }
        ]
        if variable_parts:
            blocks.append({"type": "text", "text": "\n\n".join(variable_parts)})
        return blocks, out
    return "\n\n".join([*stable_parts, *variable_parts]), out


def _normalize_anthropic_tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Accept openai-tools or already-converted anthropic-tools payloads."""
    if not tools:
        return []
    out: list[dict[str, Any]] = []
    for tool in tools:
        if tool.get("type") == "function":
            fn = tool.get("function") or {}
            out.append(
                {
                    "name": fn.get("name"),
                    "description": fn.get("description") or "",
                    "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
                }
            )
            continue
        if tool.get("name") and ("input_schema" in tool or "parameters" in tool):
            out.append(
                {
                    "name": tool.get("name"),
                    "description": tool.get("description") or "",
                    "input_schema": tool.get("input_schema")
                    or tool.get("parameters")
                    or {"type": "object", "properties": {}},
                }
            )
    return out


class AnthropicProvider:
    def __init__(
        self,
        *,
        pack: CompatibilityPack,
        api_key: str,
        base_url: str = "https://api.anthropic.com",
        api_version: str = "2023-06-01",
        timeout: float = 60.0,
        client: httpx.Client | None = None,
    ) -> None:
        self._pack = pack
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.api_version = api_version
        self.timeout = timeout
        self._client = client
        self.last_body_hash: str = ""
        self.last_prepared_chars: int = 0

    @property
    def pack(self) -> CompatibilityPack:
        return self._pack

    def _headers(self) -> dict[str, str]:
        return {
            "content-type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": self.api_version,
        }

    def _body(
        self,
        messages: list[dict[str, str]],
        *,
        stream: bool,
        temperature: float | None,
        max_tokens: int,
        tools: list[dict[str, Any]] | None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        opts = filter_request_options(self._pack, options)
        use_cache = bool(
            opts.get("cache_prefix", self._pack.capabilities.cache_prefix)
        )
        measure_opts = dict(opts)
        measure_opts["cache_prefix"] = use_cache
        prepared = prepare_request_body(
            dialect=self._pack.tool_dialect,
            provider=self._pack.provider,
            model=self._pack.model,
            messages=messages,
            tools=tools,
            max_tokens=max_tokens,
            temperature=temperature,
            options=measure_opts,
            stream=stream,
        )
        self.last_body_hash = prepared.body_hash
        self.last_prepared_chars = prepared.body_chars
        # Send the same native system/messages/tools that were measured.
        body: dict[str, Any] = {
            "model": self._pack.model,
            "messages": prepared.messages_wire,
            "max_tokens": max_tokens,
            "stream": stream,
        }
        if prepared.native_system:
            body["system"] = prepared.native_system
        thinking = opts.get("thinking")
        has_thinking = isinstance(thinking, dict)
        temp = temperature
        if temp is None and "temperature_hint" in opts:
            temp = float(opts["temperature_hint"])
        if (
            temp is not None
            and should_send_temperature(
                self._pack.capabilities, has_thinking=has_thinking
            )
        ):
            body["temperature"] = temp
        # Lot 4: extended thinking / adaptive effort when the pack supports it.
        if has_thinking:
            body["thinking"] = thinking
            # Thinking models require temperature unset or 1 — drop conflicting hints.
            body.pop("temperature", None)
        from double_miroir.adapters.providers.native_controls import native_sampling_wire
        body.update(native_sampling_wire(self._pack.tool_dialect, opts))
        if "top_p" in opts:
            body.pop("temperature", None)
        if prepared.tools_wire:
            body["tools"] = prepared.tools_wire
        return body

    def _client_or_new(self) -> tuple[httpx.Client, bool]:
        if self._client is not None:
            return self._client, False
        return httpx.Client(timeout=self.timeout), True

    def complete(self, request: CompletionRequest) -> CompletionResult:
        body = self._body(
            request.messages,
            stream=False,
            temperature=request.temperature,
            max_tokens=request.max_tokens,
            tools=request.tools,
            options=request.options,
        )
        client, owns = self._client_or_new()
        try:
            try:
                resp = client.post(
                    f"{self.base_url}/v1/messages",
                    headers=self._headers(),
                    json=body,
                )
            except httpx.TimeoutException as exc:
                raise ProviderTimeoutError(
                    f"{self._pack.provider} timeout", provider=self._pack.provider
                ) from exc
            except httpx.HTTPError as exc:
                raise ProviderError(
                    f"{self._pack.provider} transport error: {exc}",
                    provider=self._pack.provider,
                    retryable=True,
                    code="transport",
                ) from exc
            if resp.status_code >= 400:
                raise map_http_error(self._pack.provider, resp.status_code, resp.text)
            data = resp.json()
        finally:
            if owns:
                client.close()
        text_parts: list[str] = []
        tool_calls: list[ToolCallDelta] = []
        for block in data.get("content") or []:
            if block.get("type") == "text":
                text_parts.append(str(block.get("text") or ""))
            elif block.get("type") == "tool_use":
                tool_calls.append(
                    ToolCallDelta(
                        id=str(block.get("id") or ""),
                        name=str(block.get("name") or ""),
                        arguments=json.dumps(block.get("input") or {}),
                    )
                )
        stop = str(data.get("stop_reason") or "end_turn")
        finish = normalize_finish_reason(
            stop, provider="anthropic", has_tool_calls=bool(tool_calls)
        )
        return CompletionResult(
            text="".join(text_parts),
            tool_calls=tool_calls,
            usage=dict(data.get("usage") or {}),
            finish_reason=finish,
            raw=data if isinstance(data, dict) else {},
        )

    def stream(
        self,
        messages: list[dict[str, str]],
        *,
        cancel_check: Callable[[], bool] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> Iterator[StreamChunk]:
        del tool_choice  # Anthropic uses tool_choice differently; default auto.
        body = self._body(
            messages,
            stream=True,
            temperature=temperature,
            max_tokens=max_tokens or 4096,
            tools=tools,
            options=options,
        )
        index = 0
        tool_acc: dict[int, dict[str, str]] = {}
        current_tool_index = -1
        raw_stop = "end_turn"
        usage: dict[str, Any] = {}
        client, owns = self._client_or_new()
        try:
            try:
                with client.stream(
                    "POST",
                    f"{self.base_url}/v1/messages",
                    headers=self._headers(),
                    json=body,
                ) as resp:
                    if resp.status_code >= 400:
                        raw = resp.read().decode("utf-8", errors="replace")
                        raise map_http_error(self._pack.provider, resp.status_code, raw)
                    for line in resp.iter_lines():
                        if cancel_check and cancel_check():
                            return
                        if not line or not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        try:
                            data = json.loads(payload)
                        except json.JSONDecodeError:
                            continue
                        et = data.get("type")
                        if et == "message_start":
                            # Lot 3: aggregate opening usage (input / cache) with end.
                            msg = data.get("message") or {}
                            start_usage = dict(msg.get("usage") or data.get("usage") or {})
                            if start_usage:
                                usage = {**usage, **start_usage}
                        elif et == "content_block_start":
                            block = data.get("content_block") or {}
                            if block.get("type") == "tool_use":
                                current_tool_index += 1
                                tool_acc[current_tool_index] = {
                                    "id": str(block.get("id") or ""),
                                    "name": str(block.get("name") or ""),
                                    "arguments": "",
                                }
                            elif block.get("type") == "thinking":
                                # Native thinking block — journal as internal later via empty text marker.
                                pass
                        elif et == "content_block_delta":
                            delta = data.get("delta") or {}
                            if delta.get("type") == "text_delta":
                                text = str(delta.get("text") or "")
                                if text:
                                    yield StreamChunk(text=text, index=index, done=False)
                                    index += 1
                            elif delta.get("type") == "thinking_delta":
                                thought = str(delta.get("thinking") or "")
                                if thought:
                                    yield StreamChunk(
                                        text=thought, index=index, done=False, internal=True
                                    )
                                    index += 1
                            elif delta.get("type") == "input_json_delta":
                                if current_tool_index >= 0:
                                    tool_acc[current_tool_index]["arguments"] += str(
                                        delta.get("partial_json") or ""
                                    )
                        elif et == "message_delta":
                            delta = data.get("delta") or {}
                            if delta.get("stop_reason"):
                                raw_stop = str(delta.get("stop_reason"))
                            end_usage = dict(data.get("usage") or {})
                            if end_usage:
                                # Merge without dropping input tokens from message_start.
                                usage = {**usage, **end_usage}
                        elif et == "message_stop":
                            break
            except httpx.TimeoutException as exc:
                raise ProviderTimeoutError(
                    f"{self._pack.provider} timeout", provider=self._pack.provider
                ) from exc
            except ProviderError:
                raise
            except httpx.HTTPError as exc:
                raise ProviderError(
                    f"{self._pack.provider} transport error: {exc}",
                    provider=self._pack.provider,
                    retryable=True,
                    code="transport",
                ) from exc
        finally:
            if owns:
                client.close()

        tool_calls = [
            ToolCallDelta(id=v["id"], name=v["name"], arguments=v["arguments"])
            for _, v in sorted(tool_acc.items())
            if v["name"]
        ]
        yield StreamChunk(
            text="",
            index=index,
            done=True,
            usage=usage,
            tool_calls=tool_calls,
            finish_reason=normalize_finish_reason(
                raw_stop, provider="anthropic", has_tool_calls=bool(tool_calls)
            ),
        )

    async def astream(
        self,
        messages: list[dict[str, str]],
        *,
        cancel_check: Callable[[], bool] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> AsyncIterator[StreamChunk]:
        for chunk in self.stream(
            messages,
            cancel_check=cancel_check,
            temperature=temperature,
            max_tokens=max_tokens,
            tools=tools,
            tool_choice=tool_choice,
            options=options,
        ):
            yield chunk


def from_env() -> AnthropicProvider | None:
    from double_miroir.adapters.providers.packs import anthropic_pack

    api_key = (os.environ.get("ANTHROPIC_API_KEY") or "").strip()
    if not api_key:
        return None
    model = (os.environ.get("ANTHROPIC_MODEL") or "claude-sonnet-4-5").strip()
    base_url = (os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com").strip()
    return AnthropicProvider(
        pack=anthropic_pack(model=model),
        api_key=api_key,
        base_url=base_url,
    )
