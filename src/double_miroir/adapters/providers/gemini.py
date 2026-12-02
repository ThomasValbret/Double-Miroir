"""Google Gemini generateContent adapter — normalized stream/complete."""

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


def _to_gemini_contents(
    messages: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    system: list[dict[str, Any]] = []
    contents: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role") or "user"
        if role == "system":
            system.append({"text": msg.get("content", "")})
            continue
        # Pass through structured tool continuation (functionCall / functionResponse).
        if msg.get("parts"):
            gem_role = "model" if role in {"assistant", "model"} else "user"
            contents.append({"role": gem_role, "parts": list(msg["parts"])})
            continue
        content = msg.get("content", "")
        gem_role = "model" if role in {"assistant", "model"} else "user"
        contents.append({"role": gem_role, "parts": [{"text": content}]})
    return system, contents


class GeminiProvider:
    def __init__(
        self,
        *,
        pack: CompatibilityPack,
        api_key: str,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        timeout: float = 60.0,
    ) -> None:
        self._pack = pack
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    @property
    def pack(self) -> CompatibilityPack:
        return self._pack

    def _model_url(self, *, stream: bool) -> str:
        action = "streamGenerateContent" if stream else "generateContent"
        return (
            f"{self.base_url}/models/{self._pack.model}:{action}"
            f"?key={self.api_key}"
            + ("&alt=sse" if stream else "")
        )

    def _body(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float | None,
        max_tokens: int | None,
        tools: list[dict[str, Any]] | None,
    ) -> dict[str, Any]:
        system, contents = _to_gemini_contents(messages)
        body: dict[str, Any] = {"contents": contents}
        if system:
            body["systemInstruction"] = {"parts": system}
        gen: dict[str, Any] = {}
        if temperature is not None:
            gen["temperature"] = temperature
        if max_tokens is not None:
            gen["maxOutputTokens"] = max_tokens
        if gen:
            body["generationConfig"] = gen
        if tools:
            decls = []
            for tool in tools:
                # Accept OpenAI-shaped or Gemini functionDeclarations-shaped tools.
                fn = tool.get("function") or tool
                decls.append(
                    {
                        "name": fn.get("name"),
                        "description": fn.get("description") or "",
                        "parameters": fn.get("parameters")
                        or fn.get("input_schema")
                        or {"type": "object"},
                    }
                )
            if decls:
                body["tools"] = [{"functionDeclarations": decls}]
        return body

    def complete(self, request: CompletionRequest) -> CompletionResult:
        body = self._body(
            request.messages,
            temperature=request.temperature,
            max_tokens=request.max_tokens,
            tools=request.tools,
        )
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(self._model_url(stream=False), json=body)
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
        text_parts: list[str] = []
        tool_calls: list[ToolCallDelta] = []
        for cand in data.get("candidates") or []:
            content = cand.get("content") or {}
            for part in content.get("parts") or []:
                if "text" in part:
                    text_parts.append(str(part["text"]))
                fc = part.get("functionCall")
                if fc:
                    tool_calls.append(
                        ToolCallDelta(
                            id=str(fc.get("name") or "call"),
                            name=str(fc.get("name") or ""),
                            arguments=json.dumps(fc.get("args") or {}),
                        )
                    )
        return CompletionResult(
            text="".join(text_parts),
            tool_calls=tool_calls,
            usage=dict(data.get("usageMetadata") or {}),
            finish_reason="tool_calls" if tool_calls else "stop",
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
        del tool_choice
        body = self._body(
            messages, temperature=temperature, max_tokens=max_tokens, tools=tools
        )
        index = 0
        tool_calls: list[ToolCallDelta] = []
        usage: dict[str, Any] = {}
        try:
            with httpx.Client(timeout=self.timeout) as client:
                with client.stream("POST", self._model_url(stream=True), json=body) as resp:
                    if resp.status_code >= 400:
                        raw = resp.read().decode("utf-8", errors="replace")
                        raise map_http_error(self._pack.provider, resp.status_code, raw)
                    for line in resp.iter_lines():
                        if cancel_check and cancel_check():
                            return
                        if not line:
                            continue
                        payload = line[5:].strip() if line.startswith("data:") else line.strip()
                        if not payload:
                            continue
                        try:
                            data = json.loads(payload)
                        except json.JSONDecodeError:
                            continue
                        if data.get("usageMetadata"):
                            usage = dict(data["usageMetadata"])
                        for cand in data.get("candidates") or []:
                            content = cand.get("content") or {}
                            for part in content.get("parts") or []:
                                if "text" in part and part["text"]:
                                    yield StreamChunk(
                                        text=str(part["text"]), index=index, done=False
                                    )
                                    index += 1
                                fc = part.get("functionCall")
                                if fc:
                                    tool_calls.append(
                                        ToolCallDelta(
                                            id=str(fc.get("name") or "call"),
                                            name=str(fc.get("name") or ""),
                                            arguments=json.dumps(fc.get("args") or {}),
                                        )
                                    )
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

        yield StreamChunk(
            text="",
            index=index,
            done=True,
            usage=usage,
            tool_calls=tool_calls,
            finish_reason="tool_calls" if tool_calls else "stop",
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


def from_env() -> GeminiProvider | None:
    api_key = (
        os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
    ).strip()
    if not api_key:
        return None
    model = (os.environ.get("GEMINI_MODEL") or "gemini-3.8-flash").strip()
    base_url = (
        os.environ.get("GEMINI_BASE_URL")
        or "https://generativelanguage.googleapis.com/v1beta"
    ).strip()
    pack = CompatibilityPack(
        provider="gemini",
        model=model,
        capabilities=ProviderCapabilities(
            streaming=True,
            tools=True,
            structured_json=True,
            vision=True,
            context_tokens=1_000_000,
        ),
        prompt_adaptation=(
            f"PROVIDER ADAPTATION gemini/{model}\n"
            "- Google Gemini generateContent dialect with functionDeclarations."
        ),
        cost_per_1k_tokens_usd=0.0015,
        quality_score=0.86,
        risk_score=0.35,
        data_residency="us",
        tool_dialect="gemini-tools",
        supported_tools=("search.cited", "files.read", "code.exec", "memory.recall"),
        error_rate=0.02,
        available=True,
    )
    return GeminiProvider(pack=pack, api_key=api_key, base_url=base_url)
