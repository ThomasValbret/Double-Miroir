"""Google Gemini generateContent adapter — normalized stream/complete."""

from __future__ import annotations

import json
import os
from contextlib import nullcontext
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
from double_miroir.adapters.providers.packs import gemini_pack
from double_miroir.adapters.providers.request_body import prepare_request_body
from double_miroir.adapters.providers.wire_options import filter_request_options


def _openai_multimodal_to_gemini_parts(content: Any) -> list[dict[str, Any]]:
    """Map harness OpenAI-shaped vision content → Gemini generateContent parts."""
    if isinstance(content, str):
        return [{"text": content}]
    if not isinstance(content, list):
        return [{"text": str(content)}]
    parts: list[dict[str, Any]] = []
    for item in content:
        if not isinstance(item, dict):
            parts.append({"text": str(item)})
            continue
        kind = str(item.get("type") or "")
        if kind == "text" or ("text" in item and kind not in {"image_url", "image"}):
            parts.append({"text": str(item.get("text") or "")})
            continue
        if kind in {"image_url", "image"}:
            url = ""
            if isinstance(item.get("image_url"), dict):
                url = str(item["image_url"].get("url") or "")
            elif item.get("url"):
                url = str(item.get("url") or "")
            if url.startswith("data:") and "," in url:
                header, b64 = url.split(",", 1)
                mime = "image/png"
                if header.startswith("data:") and ";" in header:
                    mime = header[5:].split(";", 1)[0] or "image/png"
                parts.append({"inline_data": {"mime_type": mime, "data": b64}})
            elif url:
                parts.append({"text": f"[unsupported remote image_url:{url[:96]}]"})
            continue
        parts.append({"text": str(item)})
    return parts or [{"text": ""}]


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
        contents.append(
            {"role": gem_role, "parts": _openai_multimodal_to_gemini_parts(content)}
        )
    return system, contents


def _part_is_thought(part: dict[str, Any]) -> bool:
    """Gemini thought parts must never surface as visible user text."""
    if part.get("thought") is True:
        return True
    if str(part.get("thought") or "").lower() in {"true", "1", "yes"}:
        return True
    return False


def _extract_parts(
    data: dict[str, Any],
    *,
    call_counter_start: int = 0,
) -> tuple[list[str], list[str], list[ToolCallDelta], str]:
    """Return (visible_texts, thought_texts, tool_calls, raw_finish)."""
    text_parts: list[str] = []
    thought_parts: list[str] = []
    tool_calls: list[ToolCallDelta] = []
    raw_finish = ""
    counter = call_counter_start
    for cand in data.get("candidates") or []:
        fr = cand.get("finishReason") or cand.get("finish_reason")
        if fr:
            raw_finish = str(fr)
        content = cand.get("content") or {}
        for part in content.get("parts") or []:
            if "text" in part and part["text"] is not None:
                piece = str(part["text"])
                if _part_is_thought(part):
                    thought_parts.append(piece)
                else:
                    text_parts.append(piece)
            fc = part.get("functionCall") or part.get("function_call")
            if fc:
                counter += 1
                name = str(fc.get("name") or "")
                # Unique call id — never collapse two same-name calls onto one id.
                raw_id = str(fc.get("id") or "").strip()
                call_id = raw_id or f"call_{name or 'tool'}_{counter}"
                sig = str(
                    part.get("thoughtSignature")
                    or part.get("thought_signature")
                    or fc.get("thoughtSignature")
                    or ""
                )
                tool_calls.append(
                    ToolCallDelta(
                        id=call_id,
                        name=name,
                        arguments=json.dumps(fc.get("args") or fc.get("arguments") or {}),
                        thought_signature=sig,
                    )
                )
    return text_parts, thought_parts, tool_calls, raw_finish


class GeminiProvider:
    def __init__(
        self,
        *,
        pack: CompatibilityPack,
        api_key: str,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        timeout: float = 60.0,
        client: httpx.Client | None = None,
    ) -> None:
        self._pack = pack
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._client = client
        self.last_body_hash: str = ""
        self.last_prepared_chars: int = 0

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
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        opts = filter_request_options(self._pack, options)
        prepared = prepare_request_body(
            dialect=self._pack.tool_dialect,
            provider=self._pack.provider,
            model=self._pack.model,
            messages=messages,
            tools=tools,
            max_tokens=max_tokens,
            temperature=temperature,
            options=opts,
            stream=False,
        )
        self.last_body_hash = prepared.body_hash
        self.last_prepared_chars = prepared.body_chars
        body: dict[str, Any] = {"contents": prepared.messages_wire}
        if prepared.native_system:
            body["systemInstruction"] = {"parts": prepared.native_system}
        gen: dict[str, Any] = {}
        temp = temperature
        if temp is None and "temperature_hint" in opts:
            temp = float(opts["temperature_hint"])
        if temp is not None:
            gen["temperature"] = temp
        if max_tokens is not None:
            gen["maxOutputTokens"] = max_tokens
        # Lot 4: thinkingConfig from resolved effort (never mixed into answer text).
        thinking = opts.get("thinkingConfig")
        if isinstance(thinking, dict):
            gen["thinkingConfig"] = thinking
        from double_miroir.adapters.providers.native_controls import native_sampling_wire
        gen.update(native_sampling_wire(self._pack.tool_dialect, opts))
        if gen:
            body["generationConfig"] = gen
        if prepared.tools_wire:
            body["tools"] = [{"functionDeclarations": prepared.tools_wire}]
            return body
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
            options=request.options,
        )
        try:
            with (nullcontext(self._client) if self._client is not None else httpx.Client(timeout=self.timeout)) as client:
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
        text_parts, _thoughts, tool_calls, raw_finish = _extract_parts(data)
        finish = normalize_finish_reason(
            raw_finish,
            provider="gemini",
            has_tool_calls=bool(tool_calls),
        )
        return CompletionResult(
            text="".join(text_parts),
            tool_calls=tool_calls,
            usage=dict(data.get("usageMetadata") or {}),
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
        del tool_choice
        body = self._body(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            tools=tools,
            options=options,
        )
        index = 0
        tool_calls: list[ToolCallDelta] = []
        usage: dict[str, Any] = {}
        raw_finish = ""
        call_counter = 0
        try:
            with (nullcontext(self._client) if self._client is not None else httpx.Client(timeout=self.timeout)) as client:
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
                        texts, thoughts, new_calls, fr = _extract_parts(
                            data, call_counter_start=call_counter
                        )
                        call_counter += len(new_calls)
                        if fr:
                            raw_finish = fr
                        for thought in thoughts:
                            if thought:
                                yield StreamChunk(
                                    text=thought, index=index, done=False, internal=True
                                )
                                index += 1
                        for text in texts:
                            if text:
                                yield StreamChunk(text=text, index=index, done=False)
                                index += 1
                        tool_calls.extend(new_calls)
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

        finish = normalize_finish_reason(
            raw_finish,
            provider="gemini",
            has_tool_calls=bool(tool_calls),
        )
        yield StreamChunk(
            text="",
            index=index,
            done=True,
            usage=usage,
            tool_calls=tool_calls,
            finish_reason=finish,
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


def from_env() -> GeminiProvider | None:
    api_key = (
        os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
    ).strip()
    if not api_key:
        return None
    model = (os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()
    base_url = (
        os.environ.get("GEMINI_BASE_URL")
        or "https://generativelanguage.googleapis.com/v1beta"
    ).strip()
    return GeminiProvider(
        pack=gemini_pack(model=model),
        api_key=api_key,
        base_url=base_url,
    )
