"""Cohere chat API adapter (simple) — normalized stream/complete."""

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
    ProviderCapabilities,
    StreamChunk,
    ToolCallDelta,
)
from double_miroir.adapters.providers.errors import (
    ProviderError,
    ProviderTimeoutError,
    map_http_error,
)


class CohereProvider:
    def __init__(
        self,
        *,
        pack: CompatibilityPack,
        api_key: str,
        base_url: str = "https://api.cohere.com",
        timeout: float = 60.0,
    ) -> None:
        self._pack = pack
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    @property
    def pack(self) -> CompatibilityPack:
        return self._pack

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _split(self, messages: list[dict[str, str]]) -> tuple[str, list[dict[str, str]], str]:
        preamble_parts: list[str] = []
        chat_history: list[dict[str, str]] = []
        user = ""
        for msg in messages:
            role = msg.get("role") or "user"
            content = msg.get("content", "")
            if role == "system":
                preamble_parts.append(content)
            elif role == "assistant":
                chat_history.append({"role": "CHATBOT", "message": content})
            elif role == "user":
                if user:
                    chat_history.append({"role": "USER", "message": user})
                user = content
            else:
                chat_history.append({"role": "USER", "message": content})
        return "\n\n".join(preamble_parts), chat_history, user

    def complete(self, request: CompletionRequest) -> CompletionResult:
        preamble, history, user = self._split(request.messages)
        body: dict[str, Any] = {
            "model": self._pack.model,
            "message": user or " ",
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
            "stream": False,
        }
        if preamble:
            body["preamble"] = preamble
        if history:
            body["chat_history"] = history
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(
                    f"{self.base_url}/v1/chat", headers=self._headers(), json=body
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
        return CompletionResult(
            text=str(data.get("text") or ""),
            tool_calls=[],
            usage=dict(data.get("meta") or {}),
            finish_reason="stop",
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
        del tools, tool_choice, options
        preamble, history, user = self._split(messages)
        body: dict[str, Any] = {
            "model": self._pack.model,
            "message": user or " ",
            "stream": True,
        }
        if temperature is not None:
            body["temperature"] = temperature
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if preamble:
            body["preamble"] = preamble
        if history:
            body["chat_history"] = history
        index = 0
        try:
            with httpx.Client(timeout=self.timeout) as client:
                with client.stream(
                    "POST", f"{self.base_url}/v1/chat", headers=self._headers(), json=body
                ) as resp:
                    if resp.status_code >= 400:
                        raw = resp.read().decode("utf-8", errors="replace")
                        raise map_http_error(self._pack.provider, resp.status_code, raw)
                    for line in resp.iter_lines():
                        if cancel_check and cancel_check():
                            return
                        if not line:
                            continue
                        try:
                            data = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if data.get("event_type") == "text-generation":
                            text = str(data.get("text") or "")
                            if text:
                                yield StreamChunk(text=text, index=index, done=False)
                                index += 1
                        if data.get("is_finished"):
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
        yield StreamChunk(text="", index=index, done=True, finish_reason="stop")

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


def from_env() -> CohereProvider | None:
    api_key = (os.environ.get("COHERE_API_KEY") or "").strip()
    if not api_key:
        return None
    model = (os.environ.get("COHERE_MODEL") or "command-r-plus").strip()
    base_url = (os.environ.get("COHERE_BASE_URL") or "https://api.cohere.com").strip()
    pack = CompatibilityPack(
        provider="cohere",
        model=model,
        capabilities=ProviderCapabilities(
            streaming=True,
            tools=False,
            structured_json=False,
            context_tokens=128_000,
        ),
        prompt_adaptation=f"PROVIDER ADAPTATION cohere/{model}\n- Cohere chat dialect.",
        cost_per_1k_tokens_usd=0.003,
        quality_score=0.75,
        risk_score=0.4,
        data_residency="us",
        tool_dialect="none",
        supported_tools=(),
        error_rate=0.03,
        available=True,
    )
    return CohereProvider(pack=pack, api_key=api_key, base_url=base_url)
