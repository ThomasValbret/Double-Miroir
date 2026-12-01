"""Provider protocol and streaming types. Domain must not import this module."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class ProviderCapabilities:
    tools: bool = False
    structured_json: bool = False
    vision: bool = False
    audio: bool = False
    context_tokens: int = 8192
    streaming: bool = True
    cache_prefix: bool = False
    cited_search: bool = False
    code_exec: bool = False


@dataclass(frozen=True)
class CompatibilityPack:
    """Provider compatibility pack (Tome 1 §5) — routing + failover inputs."""

    provider: str
    model: str
    capabilities: ProviderCapabilities
    prompt_adaptation: str
    cost_per_1k_tokens_usd: float = 0.0
    resume_strategy: str = "portable_checkpoint"
    # Higher is better for quality; lower is safer for risk (0–1 scales).
    quality_score: float = 0.5
    risk_score: float = 0.5
    data_residency: str = "any"
    tool_dialect: str = "generic"
    # Named tool capabilities the provider pack supports for failover checks.
    supported_tools: tuple[str, ...] = ()
    error_rate: float = 0.0
    available: bool = True


@dataclass
class StreamChunk:
    """One streamed unit (usually a token)."""

    text: str
    index: int
    done: bool = False
    usage: dict = field(default_factory=dict)


class Provider(Protocol):
    """Normalized streaming provider surface."""

    @property
    def pack(self) -> CompatibilityPack: ...

    def stream(
        self,
        messages: list[dict[str, str]],
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> Iterator[StreamChunk]: ...

    def astream(
        self,
        messages: list[dict[str, str]],
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> AsyncIterator[StreamChunk]: ...
