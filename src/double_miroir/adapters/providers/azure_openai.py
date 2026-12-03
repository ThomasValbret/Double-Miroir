"""Azure OpenAI adapter (Chat Completions + api-version query)."""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import httpx

from double_miroir.adapters.providers.base import (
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
from double_miroir.adapters.providers.openai_compatible import (
    OpenAICompatibleProvider,
    default_openai_compat_pack,
    _parse_tool_calls,
)


class AzureOpenAIProvider(OpenAICompatibleProvider):
    """OpenAI-compatible client that appends Azure `api-version` on each call."""

    def __init__(self, *, api_version: str, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.api_version = api_version

    def _url(self) -> str:
        return f"{self.base_url}/chat/completions?api-version={self.api_version}"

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
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(self._url(), headers=self._headers(), json=body)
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
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        return CompletionResult(
            text=str(message.get("content") or ""),
            tool_calls=_parse_tool_calls(message.get("tool_calls")),
            usage=dict(data.get("usage") or {}),
            finish_reason=str(choice.get("finish_reason") or "stop"),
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
        index = 0
        tool_acc: dict[int, dict[str, str]] = {}
        finish_reason = ""
        usage: dict[str, Any] = {}
        try:
            with httpx.Client(timeout=self.timeout) as client:
                with client.stream("POST", self._url(), headers=self._headers(), json=body) as resp:
                    if resp.status_code >= 400:
                        raw = resp.read().decode("utf-8", errors="replace")
                        raise map_http_error(self._pack.provider, resp.status_code, raw)
                    for line in resp.iter_lines():
                        if cancel_check and cancel_check():
                            return
                        if not line or not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if payload == "[DONE]":
                            break
                        try:
                            data = json.loads(payload)
                        except json.JSONDecodeError:
                            continue
                        if data.get("usage"):
                            usage = dict(data["usage"])
                        choice = (data.get("choices") or [{}])[0]
                        delta = choice.get("delta") or {}
                        if choice.get("finish_reason"):
                            finish_reason = str(choice["finish_reason"])
                        text = delta.get("content") or ""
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
            finish_reason=finish_reason or ("tool_calls" if tool_calls else "stop"),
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


def from_env() -> AzureOpenAIProvider | None:
    api_key = (os.environ.get("AZURE_OPENAI_API_KEY") or "").strip()
    endpoint = (os.environ.get("AZURE_OPENAI_ENDPOINT") or "").strip().rstrip("/")
    deployment = (os.environ.get("AZURE_OPENAI_DEPLOYMENT") or "").strip()
    api_version = (os.environ.get("AZURE_OPENAI_API_VERSION") or "2024-06-01").strip()
    if not api_key or not endpoint or not deployment:
        return None
    pack = default_openai_compat_pack(
        provider="azure-openai",
        model=deployment,
        prompt_adaptation=(
            f"PROVIDER ADAPTATION azure-openai/{deployment}\n"
            "- Azure OpenAI Chat Completions dialect."
        ),
        cost_per_1k_tokens_usd=0.005,
        quality_score=0.88,
        risk_score=0.3,
        data_residency=(os.environ.get("AZURE_OPENAI_DATA_RESIDENCY") or "eu").strip(),
    )
    return AzureOpenAIProvider(
        api_version=api_version,
        pack=pack,
        base_url=f"{endpoint}/openai/deployments/{deployment}",
        api_key=api_key,
        api_key_header="api-key",
        api_key_prefix="",
    )
