"""Mock provider Gamma — cheaper / fewer tools (failover degradation target)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

from double_miroir.adapters.providers.base import (
    CompatibilityPack,
    CompletionRequest,
    CompletionResult,
    ProviderCapabilities,
    StreamChunk,
)

PACK = CompatibilityPack(
    provider="mock-gamma",
    model="gamma-lite",
    capabilities=ProviderCapabilities(
        streaming=True,
        tools=False,
        structured_json=True,
        context_tokens=2048,
    ),
    prompt_adaptation=(
        "PROVIDER ADAPTATION mock-gamma/gamma-lite\n"
        "- Reply briefly with prefix 'gamma:'.\n"
        "- No tool dialect; text-only."
    ),
    cost_per_1k_tokens_usd=0.0004,
    quality_score=0.4,
    risk_score=0.2,
    data_residency="any",
    tool_dialect="none",
    supported_tools=(),
    error_rate=0.05,
)


class MockGammaProvider:
    """Low-cost stub without tools — used to exercise explicit degradation."""

    def __init__(self, pack: CompatibilityPack | None = None) -> None:
        self._pack = pack or PACK

    @property
    def pack(self) -> CompatibilityPack:
        return self._pack

    def _reply(self, messages: list[dict[str, str]]) -> str:
        current = ""
        for msg in messages:
            if msg.get("layer") == "current" or msg.get("role") == "user":
                current = msg.get("content", "")
        snippet = (current.strip() or "hello")[:40]
        return f"gamma: {snippet}"

    def complete(self, request: CompletionRequest) -> CompletionResult:
        return CompletionResult(
            text=self._reply(request.messages),
            usage={"output_tokens": 1},
            finish_reason="stop",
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
        del temperature, max_tokens, tools, tool_choice, options
        text = self._reply(messages)
        if cancel_check and cancel_check():
            return
        yield StreamChunk(text=text, index=0, done=False)
        yield StreamChunk(
            text="", index=1, done=True, usage={"output_tokens": 1}, finish_reason="stop"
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
