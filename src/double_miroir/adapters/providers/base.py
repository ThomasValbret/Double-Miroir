"""Provider protocol and streaming types. Domain must not import this module."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class ProviderCapabilities:
    tools: bool = False
    structured_json: bool = False
    vision: bool = False
    audio: bool = False
    context_tokens: int = 8192
    # Hard max for completion tokens (Auto *and* explicit ceilings).
    # None → no model-side output cap beyond the context window.
    # Calibrated from documented / probed model capacity (Partie II §9.4).
    max_output_tokens: int | None = None
    streaming: bool = True
    cache_prefix: bool = False
    cited_search: bool = False
    code_exec: bool = False
    # Wire contract — unsupported knobs are omitted or refused explicitly.
    supports_temperature: bool = True
    supports_stream_options: bool = False
    supports_reasoning_effort: bool = False
    supports_thinking: bool = False
    supports_parallel_tool_calls: bool = True
    # OpenAI-shaped: max_tokens | max_completion_tokens ; Gemini: maxOutputTokens
    max_tokens_field: str = "max_tokens"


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
    # Version the provider adaptation text independently of model id.
    adaptation_version: str = "1"

    def adaptation_fingerprint(self) -> str:
        import hashlib

        body = self.prompt_adaptation or ""
        payload = f"{self.provider}:{self.model}:{self.adaptation_version}:{body}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def adaptation_meta(self) -> dict[str, str]:
        return {
            "adaptation_version": self.adaptation_version,
            "adaptation_fingerprint": self.adaptation_fingerprint(),
            "provider": self.provider,
            "model": self.model,
        }


@dataclass(frozen=True)
class ToolCallDelta:
    """Normalized tool call fragment from a provider stream or completion."""

    id: str
    name: str
    arguments: str  # JSON string (may be partial while streaming)
    # Gemini thought signatures (and similar opaque vendor tokens) for continuation.
    thought_signature: str = ""


@dataclass
class StreamChunk:
    """One streamed unit (token, tool call, or terminal marker)."""

    text: str
    index: int
    done: bool = False
    usage: dict = field(default_factory=dict)
    tool_calls: list[ToolCallDelta] = field(default_factory=list)
    # stop | tool_calls | length | refusal | interrupted | error | ""
    finish_reason: str = ""
    # Internal/reasoning content is never shown to the user (filtered upstream).
    internal: bool = False


@dataclass(frozen=True)
class CompletionRequest:
    """Normalized non-streaming request for aux models (intent, rewrite, …)."""

    messages: list[dict[str, str]]
    temperature: float = 0.0
    max_tokens: int = 256
    tools: list[dict[str, Any]] | None = None
    tool_choice: str | dict[str, Any] | None = None
    response_format: dict[str, Any] | None = None
    # Provider-native extras (effort / thinking / reasoning_effort, …).
    options: dict[str, Any] | None = None


@dataclass(frozen=True)
class CompletionResult:
    text: str
    tool_calls: list[ToolCallDelta] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    finish_reason: str = "stop"
    raw: dict[str, Any] = field(default_factory=dict)


class Provider(Protocol):
    """Normalized streaming + completion provider surface."""

    @property
    def pack(self) -> CompatibilityPack: ...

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
    ) -> Iterator[StreamChunk]: ...

    def astream(
        self,
        messages: list[dict[str, str]],
        *,
        cancel_check: Callable[[], bool] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> AsyncIterator[StreamChunk]: ...

    def complete(self, request: CompletionRequest) -> CompletionResult: ...
