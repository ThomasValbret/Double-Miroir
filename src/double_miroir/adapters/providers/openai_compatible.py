"""OpenAI Chat Completions–compatible HTTP adapter (base_url + api_key).

Used by OpenAI, Azure OpenAI, Mistral, Groq, DeepSeek, Ollama, and generic
OpenAI-compatible endpoints. Streaming (SSE) + tools + errors are normalized.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any
from urllib.parse import urlparse

import httpx

from double_miroir.adapters.providers.base import (
    CompatibilityPack,
    CompletionRequest,
    CompletionResult,
    ProviderCapabilities,
    StreamChunk,
    ToolCallDelta,
)
from double_miroir.adapters.providers.errors import (
    ProviderError,
    ProviderTimeoutError,
    map_http_error,
)
from double_miroir.adapters.providers.finish import normalize_finish_reason
from double_miroir.adapters.providers.request_body import (
    flatten_openai_messages,
    prepare_request_body,
)
from double_miroir.adapters.providers.wire_options import (
    filter_request_options,
    max_tokens_wire_key,
    should_send_parallel_tool_calls,
    should_send_stream_options,
    should_send_temperature,
)
from double_miroir.app.tools.execution_allowlist import CHAT_SUPPORTED_TOOLS


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def default_openai_compat_pack(
    *,
    provider: str,
    model: str,
    prompt_adaptation: str,
    cost_per_1k_tokens_usd: float = 0.002,
    quality_score: float = 0.75,
    risk_score: float = 0.4,
    data_residency: str = "any",
    tool_dialect: str = "openai-tools",
    context_tokens: int = 128_000,
) -> CompatibilityPack:
    return CompatibilityPack(
        provider=provider,
        model=model,
        capabilities=ProviderCapabilities(
            streaming=True,
            tools=True,
            structured_json=True,
            vision=False,
            context_tokens=context_tokens,
            cache_prefix=False,
            cited_search=False,
            code_exec=False,
        ),
        prompt_adaptation=prompt_adaptation,
        cost_per_1k_tokens_usd=cost_per_1k_tokens_usd,
        quality_score=quality_score,
        risk_score=risk_score,
        data_residency=data_residency,
        tool_dialect=tool_dialect,
        supported_tools=CHAT_SUPPORTED_TOOLS,
        error_rate=0.02,
        available=True,
    )


def _flatten_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Map internal role/layer dicts to OpenAI chat messages (shared contract)."""
    return flatten_openai_messages(messages)


def _parse_tool_calls(raw: Any) -> list[ToolCallDelta]:
    if not raw:
        return []
    out: list[ToolCallDelta] = []
    for tc in raw:
        fn = tc.get("function") or {}
        out.append(
            ToolCallDelta(
                id=str(tc.get("id") or ""),
                name=str(fn.get("name") or ""),
                arguments=str(fn.get("arguments") or ""),
            )
        )
    return out


class OpenAICompatibleProvider:
    """HTTP adapter for any OpenAI Chat Completions–compatible endpoint."""

    def __init__(
        self,
        *,
        pack: CompatibilityPack,
        base_url: str,
        api_key: str = "",
        api_key_header: str = "Authorization",
        api_key_prefix: str = "Bearer ",
        timeout: float = 60.0,
        default_temperature: float = 0.7,
        extra_headers: dict[str, str] | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self._pack = pack
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.api_key_header = api_key_header
        self.api_key_prefix = api_key_prefix
        self.timeout = timeout
        self.default_temperature = default_temperature
        self.extra_headers = dict(extra_headers or {})
        self._client = client
        self._owns_client = client is None
        self.last_body_hash: str | None = None
        self.last_prepared_chars: int | None = None

    @property
    def pack(self) -> CompatibilityPack:
        return self._pack

    def _is_openrouter(self) -> bool:
        url = urlparse(self.base_url)
        return url.scheme == "https" and url.hostname in {"openrouter.ai", "eu.openrouter.ai", "us.openrouter.ai"}

    def _usage(self, data: dict[str, Any]) -> dict[str, Any]:
        raw = data.get("usage")
        usage = dict(raw) if isinstance(raw, dict) else {}
        # A vendor-specific cost field has no portable billing semantics.
        usage.pop("_openrouter_reported_cost_usd", None)
        if self._is_openrouter() and "cost" in usage:
            usage["_openrouter_reported_cost_usd"] = usage["cost"]
        return usage

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", **self.extra_headers}
        if self.api_key:
            headers[self.api_key_header] = f"{self.api_key_prefix}{self.api_key}"
        return headers

    def _client_or_new(self) -> httpx.Client:
        if self._client is not None:
            return self._client
        return httpx.Client(timeout=self.timeout)

    def _build_body(
        self,
        messages: list[dict[str, str]],
        *,
        stream: bool,
        temperature: float | None,
        max_tokens: int | None,
        tools: list[dict[str, Any]] | None,
        tool_choice: str | dict[str, Any] | None,
        response_format: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        caps = self._pack.capabilities
        opts = filter_request_options(self._pack, options)
        # Luna tier + function tools on Chat Completions: the API rejects the default
        # reasoning effort (HTTP 400) unless reasoning_effort='none' is explicit.
        from double_miroir.adapters.providers.native_controls import tools_require_effort_none
        if tools and not opts.get("reasoning_effort") and tools_require_effort_none(self._pack):
            opts = {**opts, "reasoning_effort": "none"}
        has_thinking = bool(opts.get("reasoning_effort") or opts.get("thinking"))
        temp = self.default_temperature if temperature is None else temperature
        if temperature is None and "temperature_hint" in opts:
            temp = float(opts["temperature_hint"])
        send_temp = should_send_temperature(caps, has_thinking=has_thinking)
        # Same measurable representation as budget (sans stream_options / secrets).
        prepared = prepare_request_body(
            dialect=self._pack.tool_dialect,
            provider=self._pack.provider,
            model=self._pack.model,
            messages=messages,
            tools=tools,
            max_tokens=max_tokens,
            temperature=temp if send_temp else None,
            tool_choice=tool_choice,
            options=opts,
            stream=stream,
        )
        self.last_body_hash = prepared.body_hash
        self.last_prepared_chars = prepared.body_chars
        body: dict[str, Any] = {
            "model": self._pack.model,
            "messages": prepared.messages_wire,
            "stream": stream,
        }
        if self._pack.provider == "allmodels":
            from double_miroir.adapters.providers.allmodels import routing_body
            body.update(routing_body(self._pack.model))
        if send_temp and temp is not None:
            body["temperature"] = temp
        if max_tokens is not None:
            body[max_tokens_wire_key(caps)] = max_tokens
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice or "auto"
            if should_send_parallel_tool_calls(caps):
                body["parallel_tool_calls"] = True
        if response_format:
            body["response_format"] = response_format
        # Lot 4: OpenAI reasoning_effort (Responses / o-series / Chat Completions).
        if opts.get("reasoning_effort"):
            body["reasoning_effort"] = opts["reasoning_effort"]
        from double_miroir.adapters.providers.native_controls import native_sampling_wire
        body.update(native_sampling_wire(self._pack.tool_dialect, opts))
        # stream_options only when the pack/endpoint advertises support.
        if self._is_openrouter():
            body["usage"] = {"include": True}
        # Generic endpoints vary. An operator can opt in for an exact base
        # URL after checking its contract; never retry a paid request merely
        # to remove a rejected usage option.
        usage_endpoints = {v.strip().rstrip("/") for v in _env("DM_OPENAI_COMPAT_USAGE_ENDPOINTS").split(",") if v.strip()}
        if stream and (should_send_stream_options(caps) or self.base_url in usage_endpoints):
            body["stream_options"] = {"include_usage": True}
        return body

    def complete(self, request: CompletionRequest) -> CompletionResult:
        body = self._build_body(
            request.messages,
            stream=False,
            temperature=request.temperature,
            max_tokens=request.max_tokens,
            tools=request.tools,
            tool_choice=request.tool_choice,
            response_format=request.response_format,
            options=request.options,
        )
        url = f"{self.base_url}/chat/completions"
        client = self._client_or_new()
        try:
            try:
                resp = client.post(url, headers=self._headers(), json=body)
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
            if self._owns_client and self._client is None:
                client.close()

        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        tool_calls = _parse_tool_calls(message.get("tool_calls"))
        return CompletionResult(
            text=str(message.get("content") or ""),
            tool_calls=tool_calls,
            usage=self._usage(data),
            finish_reason=normalize_finish_reason(
                str(choice.get("finish_reason") or "stop"),
                provider=self._pack.provider,
                has_tool_calls=bool(tool_calls),
            ),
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
        body = self._build_body(
            messages,
            stream=True,
            temperature=temperature,
            max_tokens=max_tokens,
            tools=tools,
            tool_choice=tool_choice,
            options=options,
        )
        url = f"{self.base_url}/chat/completions"
        client = self._client_or_new()
        index = 0
        tool_acc: dict[int, dict[str, str]] = {}
        finish_reason = ""
        usage: dict[str, Any] = {}
        try:
            try:
                with client.stream("POST", url, headers=self._headers(), json=body) as resp:
                    if resp.status_code >= 400:
                        raw = resp.read().decode("utf-8", errors="replace")
                        raise map_http_error(self._pack.provider, resp.status_code, raw)
                    for line in resp.iter_lines():
                        if cancel_check and cancel_check():
                            return
                        if not line:
                            continue
                        if line.startswith("data:"):
                            payload = line[5:].strip()
                        else:
                            continue
                        if payload == "[DONE]":
                            break
                        try:
                            data = json.loads(payload)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(data.get("usage"), dict):
                            # Usage-only final SSE frames have no choices. Merge
                            # counters from cumulative snapshots, never sum them.
                            usage.update({k:v for k,v in self._usage(data).items() if v is not None})
                        choice = (data.get("choices") or [{}])[0]
                        delta = choice.get("delta") or {}
                        fr = choice.get("finish_reason")
                        if fr:
                            finish_reason = str(fr)
                        text = delta.get("content") or ""
                        # Never surface reasoning/internal fields if a vendor sends them.
                        if delta.get("reasoning_content") or delta.get("reasoning"):
                            yield StreamChunk(
                                text=str(
                                    delta.get("reasoning_content") or delta.get("reasoning") or ""
                                ),
                                index=index,
                                done=False,
                                internal=True,
                            )
                            index += 1
                        for tc in delta.get("tool_calls") or []:
                            ti = int(tc.get("index") or 0)
                            slot = tool_acc.setdefault(
                                ti, {"id": "", "name": "", "arguments": ""}
                            )
                            if tc.get("id"):
                                slot["id"] = str(tc["id"])
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["name"] = str(fn["name"])
                            if fn.get("arguments"):
                                slot["arguments"] += str(fn["arguments"])
                        if text:
                            yield StreamChunk(text=text, index=index, done=False)
                            index += 1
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
            if self._owns_client and self._client is None:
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
                finish_reason or ("tool_calls" if tool_calls else "stop"),
                provider=self._pack.provider,
                has_tool_calls=bool(tool_calls),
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


def from_env_openai_compatible(
    *,
    provider: str = "openai-compatible",
    base_url_env: str = "OPENAI_COMPAT_BASE_URL",
    api_key_env: str = "OPENAI_COMPAT_API_KEY",
    model_env: str = "OPENAI_COMPAT_MODEL",
    default_model: str = "gpt-4o-mini",
    default_base_url: str = "",
) -> OpenAICompatibleProvider | None:
    """Build a provider from env vars; return None if base_url missing."""
    base_url = _env(base_url_env, default_base_url)
    if not base_url:
        return None
    model = _env(model_env, default_model)
    api_key = _env(api_key_env)
    pack = default_openai_compat_pack(
        provider=provider,
        model=model,
        prompt_adaptation=(
            f"PROVIDER ADAPTATION {provider}/{model}\n"
            "- OpenAI-compatible Chat Completions dialect.\n"
            "- Prefer tool calls for verifiable or changing facts."
        ),
    )
    return OpenAICompatibleProvider(pack=pack, base_url=base_url, api_key=api_key)
