"""Mock provider Beta — second stub with a distinct dialect."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator

from double_miroir.adapters.providers.base import (
    CompatibilityPack,
    ProviderCapabilities,
    StreamChunk,
)

PACK = CompatibilityPack(
    provider="mock-beta",
    model="beta-mirror",
    capabilities=ProviderCapabilities(
        streaming=True,
        structured_json=True,
        tools=True,
        cited_search=True,
        code_exec=True,
        context_tokens=8192,
    ),
    prompt_adaptation=(
        "PROVIDER ADAPTATION mock-beta/beta-mirror\n"
        "- Mirror the user message in reverse word order.\n"
        "- Prefix the answer with 'beta:'."
    ),
    cost_per_1k_tokens_usd=0.002,
    quality_score=0.85,
    risk_score=0.45,
    data_residency="us",
    tool_dialect="beta-tools",
    supported_tools=("search.cited", "files.read", "code.exec"),
    error_rate=0.02,
)


class MockBetaProvider:
    """Stub that streams a reversed-word reply."""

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
        words = current.strip().split()
        if not words:
            words = ["hello"]
        mirrored = " ".join(reversed(words[-12:]))
        return f"beta: {mirrored}"

    def stream(
        self,
        messages: list[dict[str, str]],
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> Iterator[StreamChunk]:
        text = self._reply(messages)
        # Character-ish chunks to exercise token streaming distinctly from alpha.
        chunks = [text[i : i + 4] for i in range(0, len(text), 4)] or [text]
        for i, piece in enumerate(chunks):
            if cancel_check and cancel_check():
                return
            yield StreamChunk(text=piece, index=i, done=False)
        yield StreamChunk(
            text="",
            index=len(chunks),
            done=True,
            usage={"output_tokens": len(chunks)},
        )

    async def astream(
        self,
        messages: list[dict[str, str]],
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> AsyncIterator[StreamChunk]:
        for chunk in self.stream(messages, cancel_check=cancel_check):
            yield chunk
