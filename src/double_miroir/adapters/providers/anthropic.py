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


def _to_anthropic_messages(
    messages: list[dict[str, str]],
) -> tuple[str, list[dict[str, Any]]]:
    system_parts: list[str] = []
    out: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role") or "user"
        content = msg.get("content", "")
        if role == "system":
            system_parts.append(content)
            continue
        if role == "tool":
            out.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": msg.get("tool_call_id") or "tool",
                            "content": content,
                        }
                    ],
                }
            )
            continue
        if role == "assistant":
            out.append({"role": "assistant", "content": content})
        else:
            out.append({"role": "user", "content": content})
    return "\n\n".join(system_parts), out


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
    ) -> dict[str, Any]:
        system, anth_messages = _to_anthropic_messages(messages)
        body: dict[str, Any] = {
            "model": self._pack.model,
            "messages": anth_messages,
            "max_tokens": max_tokens,
            "stream": stream,
        }
        if system:
            body["system"] = system
        if temperature is not None:
            body["temperature"] = temperature
        anth_tools = _normalize_anthropic_tools(tools)
        if anth_tools:
            body["tools"] = anth_tools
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
        finish = "tool_calls" if stop == "tool_use" else "stop"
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
    ) -> Iterator[StreamChunk]:
        del tool_choice  # Anthropic uses tool_choice differently; default auto.
        body = self._body(
            messages,
            stream=True,
            temperature=temperature,
            max_tokens=max_tokens or 4096,
            tools=tools,
        )
        index = 0
        tool_acc: dict[int, dict[str, str]] = {}
        current_tool_index = -1
        finish_reason = "stop"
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
                        elif et == "content_block_delta":
                            delta = data.get("delta") or {}
                            if delta.get("type") == "text_delta":
                                text = str(delta.get("text") or "")
                                if text:
                                    yield StreamChunk(text=text, index=index, done=False)
                                    index += 1
                            elif delta.get("type") == "input_json_delta":
                                if current_tool_index >= 0:
                                    tool_acc[current_tool_index]["arguments"] += str(
                                        delta.get("partial_json") or ""
                                    )
                        elif et == "message_delta":
                            delta = data.get("delta") or {}
                            if delta.get("stop_reason") == "tool_use":
                                finish_reason = "tool_calls"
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
            finish_reason=finish_reason if not tool_calls else "tool_calls",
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
    ) -> AsyncIterator[StreamChunk]:
        for chunk in self.stream(
            messages,
            cancel_check=cancel_check,
            temperature=temperature,
            max_tokens=max_tokens,
            tools=tools,
            tool_choice=tool_choice,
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
