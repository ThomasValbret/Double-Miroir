"""Central measured inference port (étape 8).

All main + aux complete/stream attempts go through this port so usage,
latency, TTFT, phase, retries and cache counters stay consistent.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Iterator
from uuid import UUID

from double_miroir.adapters.providers.base import (
    CompletionRequest,
    CompletionResult,
    Provider,
    StreamChunk,
)
from double_miroir.app.usage.normalize import NormalizedUsage, normalize_usage


@dataclass
class CallRecord:
    phase: str
    provider: str
    model: str
    endpoint: str = ""
    kind: str = "main"  # main | aux | embedding | retry | tool
    attempt: int = 1
    ok: bool = True
    interrupted: bool = False
    error: str = ""
    latency_ms: float | None = None
    ttft_ms: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    reflection_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    quality: str = "unknown"
    cost_usd: float | None = None
    prompt_id: str = ""
    prompt_version: str = ""
    prompt_fingerprint: str = ""
    run_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CallPort:
    """Instrument provider.complete / provider.stream near the gateway edge."""

    _records: list[CallRecord] = field(default_factory=list)

    def records(self) -> list[CallRecord]:
        return list(self._records)

    def clear(self) -> None:
        self._records.clear()

    def summary(self) -> dict[str, Any]:
        by_phase: dict[str, int] = {}
        aux = 0
        main = 0
        for r in self._records:
            by_phase[r.phase] = by_phase.get(r.phase, 0) + 1
            if r.kind in {"aux", "embedding"} or r.phase.startswith(
                ("title", "suggest", "extract", "compact", "classify", "rewrite", "verify")
            ):
                aux += 1
            elif r.kind == "main" or r.phase.startswith("main"):
                main += 1
        return {
            "calls": len(self._records),
            "main_calls": main,
            "aux_calls": aux,
            "by_phase": by_phase,
            "records": [r.to_dict() for r in self._records],
        }

    def complete(
        self,
        provider: Provider,
        request: CompletionRequest,
        *,
        phase: str,
        kind: str = "aux",
        run_id: UUID | None = None,
        endpoint: str = "",
        cost_per_1k: float | None = None,
        prompt_meta: dict[str, str] | None = None,
        attempt: int = 1,
    ) -> tuple[CompletionResult, CallRecord]:
        pack = provider.pack
        rate = (
            float(cost_per_1k)
            if cost_per_1k is not None
            else float(getattr(pack, "cost_per_1k_tokens_usd", 0.0) or 0.0)
        )
        t0 = time.perf_counter()
        err = ""
        ok = True
        result: CompletionResult | None = None
        try:
            result = provider.complete(request)
        except Exception as exc:  # noqa: BLE001 — recorded then re-raised
            ok = False
            err = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            latency = (time.perf_counter() - t0) * 1000.0
            usage_raw = dict(result.usage) if result is not None else {}
            nu = normalize_usage(
                usage_raw,
                kind=kind,
                provider=pack.provider,
                model=pack.model,
                cost_per_1k=rate,
                latency_ms=latency,
            )
            meta = prompt_meta or {}
            rec = CallRecord(
                phase=phase,
                provider=pack.provider,
                model=pack.model,
                endpoint=endpoint,
                kind=kind,
                attempt=attempt,
                ok=ok,
                error=err,
                latency_ms=round(latency, 3),
                ttft_ms=None,
                input_tokens=nu.input_tokens,
                output_tokens=nu.output_tokens,
                reflection_tokens=nu.reflection_tokens,
                cache_read_tokens=nu.cache_read_tokens,
                cache_write_tokens=nu.cache_write_tokens,
                quality=nu.quality,
                cost_usd=nu.cost_usd,
                prompt_id=str(meta.get("prompt_id") or ""),
                prompt_version=str(meta.get("prompt_version") or ""),
                prompt_fingerprint=str(meta.get("prompt_fingerprint") or ""),
                run_id=str(run_id) if run_id else "",
            )
            self._records.append(rec)
        assert result is not None
        return result, rec

    def stream(
        self,
        provider: Provider,
        messages: list[dict[str, Any]],
        *,
        phase: str = "main",
        kind: str = "main",
        run_id: UUID | None = None,
        endpoint: str = "",
        cost_per_1k: float | None = None,
        prompt_meta: dict[str, str] | None = None,
        attempt: int = 1,
        cancel_check: Callable[[], bool] | None = None,
        **stream_kwargs: Any,
    ) -> Iterator[tuple[StreamChunk, CallRecord | None]]:
        """Yield (chunk, record_or_None). Final done chunk carries the CallRecord."""
        pack = provider.pack
        rate = (
            float(cost_per_1k)
            if cost_per_1k is not None
            else float(getattr(pack, "cost_per_1k_tokens_usd", 0.0) or 0.0)
        )
        t0 = time.perf_counter()
        ttft: float | None = None
        usage_raw: dict[str, Any] = {}
        interrupted = False
        err = ""
        ok = True
        meta = prompt_meta or {}
        try:
            for chunk in provider.stream(
                messages, cancel_check=cancel_check, **stream_kwargs
            ):
                if ttft is None and (chunk.text or chunk.tool_calls) and not chunk.internal:
                    ttft = (time.perf_counter() - t0) * 1000.0
                if chunk.usage:
                    usage_raw = dict(chunk.usage)
                if cancel_check and cancel_check():
                    interrupted = True
                if chunk.done:
                    latency = (time.perf_counter() - t0) * 1000.0
                    nu = normalize_usage(
                        usage_raw,
                        kind=kind,
                        provider=pack.provider,
                        model=pack.model,
                        cost_per_1k=rate,
                        latency_ms=latency,
                        ttft_ms=ttft,
                    )
                    rec = CallRecord(
                        phase=phase,
                        provider=pack.provider,
                        model=pack.model,
                        endpoint=endpoint,
                        kind=kind,
                        attempt=attempt,
                        ok=ok and not interrupted,
                        interrupted=interrupted,
                        error=err,
                        latency_ms=round(latency, 3),
                        ttft_ms=round(ttft, 3) if ttft is not None else None,
                        input_tokens=nu.input_tokens,
                        output_tokens=nu.output_tokens,
                        reflection_tokens=nu.reflection_tokens,
                        cache_read_tokens=nu.cache_read_tokens,
                        cache_write_tokens=nu.cache_write_tokens,
                        quality=nu.quality,
                        cost_usd=nu.cost_usd,
                        prompt_id=str(meta.get("prompt_id") or ""),
                        prompt_version=str(meta.get("prompt_version") or ""),
                        prompt_fingerprint=str(meta.get("prompt_fingerprint") or ""),
                        run_id=str(run_id) if run_id else "",
                    )
                    self._records.append(rec)
                    yield chunk, rec
                    return
                yield chunk, None
        except Exception as exc:  # noqa: BLE001
            ok = False
            err = f"{type(exc).__name__}: {exc}"
            latency = (time.perf_counter() - t0) * 1000.0
            nu = normalize_usage(
                usage_raw,
                kind=kind,
                provider=pack.provider,
                model=pack.model,
                cost_per_1k=rate,
                latency_ms=latency,
                ttft_ms=ttft,
            )
            rec = CallRecord(
                phase=phase,
                provider=pack.provider,
                model=pack.model,
                endpoint=endpoint,
                kind=kind,
                attempt=attempt,
                ok=False,
                interrupted=interrupted,
                error=err,
                latency_ms=round(latency, 3),
                ttft_ms=round(ttft, 3) if ttft is not None else None,
                input_tokens=nu.input_tokens,
                output_tokens=nu.output_tokens,
                reflection_tokens=nu.reflection_tokens,
                cache_read_tokens=nu.cache_read_tokens,
                cache_write_tokens=nu.cache_write_tokens,
                quality=nu.quality,
                cost_usd=nu.cost_usd,
                prompt_id=str(meta.get("prompt_id") or ""),
                prompt_version=str(meta.get("prompt_version") or ""),
                prompt_fingerprint=str(meta.get("prompt_fingerprint") or ""),
                run_id=str(run_id) if run_id else "",
            )
            self._records.append(rec)
            raise
