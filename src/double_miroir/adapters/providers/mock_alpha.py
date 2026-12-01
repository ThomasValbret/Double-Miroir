"""Mock provider Alpha — deterministic token stream (mockable adapter)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator

from double_miroir.adapters.providers.base import (
    CompatibilityPack,
    ProviderCapabilities,
    StreamChunk,
)

PACK = CompatibilityPack(
    provider="mock-alpha",
    model="alpha-echo",
    capabilities=ProviderCapabilities(
        streaming=True,
        tools=True,
        cited_search=True,
        context_tokens=4096,
    ),
    prompt_adaptation=(
        "PROVIDER ADAPTATION mock-alpha/alpha-echo\n"
        "- Reply as a short echo of the user goal.\n"
        "- Prefix the answer with 'alpha:'."
    ),
    cost_per_1k_tokens_usd=0.001,
    quality_score=0.7,
    risk_score=0.3,
    data_residency="eu",
    tool_dialect="alpha-tools",
    supported_tools=("search.cited", "files.read"),
    error_rate=0.01,
)


class MockAlphaProvider:
    """Stub that streams a fixed reply derived from the last user layer."""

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
        snippet = current.strip().splitlines()[-1] if current.strip() else "hello"
        if len(snippet) > 80:
            snippet = snippet[:77] + "..."
        return f"alpha: {snippet}"

    def stream(
        self,
        messages: list[dict[str, str]],
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> Iterator[StreamChunk]:
        text = self._reply(messages)
        tokens = text.split(" ")
        for i, tok in enumerate(tokens):
            if cancel_check and cancel_check():
                return
            piece = tok if i == 0 else f" {tok}"
            yield StreamChunk(text=piece, index=i, done=False)
        yield StreamChunk(
            text="",
            index=len(tokens),
            done=True,
            usage={"output_tokens": len(tokens)},
        )

    async def astream(
        self,
        messages: list[dict[str, str]],
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> AsyncIterator[StreamChunk]:
        for chunk in self.stream(messages, cancel_check=cancel_check):
            yield chunk
