"""Central measured inference port (étape 8).

All main + aux complete/stream attempts go through this port so usage,
latency, TTFT, phase, retries and cache counters stay consistent.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Iterator, Sequence
from uuid import UUID
from threading import RLock

from double_miroir.adapters.providers.base import (
    CompletionRequest,
    CompletionResult,
    Provider,
    StreamChunk,
)
from double_miroir.app.usage.normalize import NormalizedUsage, normalize_usage

# Layers excluded from the stable provider-cache prefix (variable corpus/memory).
_VARIABLE_PREFIX_LAYERS = frozenset(
    {
        "current",
        "data",
        "history",
        "memory",
        "compaction",
        "corpus",
        "evidence",
        "artifacts",
    }
)


def stable_prefix_fingerprint(messages: Sequence[dict[str, Any]]) -> str:
    """Hash the stable system/tool prefix, excluding variable corpus/memory/history."""
    stable: list[dict[str, Any]] = []
    for msg in messages:
        layer = str(msg.get("layer") or "")
        role = str(msg.get("role") or "")
        if layer in _VARIABLE_PREFIX_LAYERS:
            continue
        if role == "user" and layer in {"", "user"}:
            # Bare user turns without an explicit stable layer are variable.
            continue
        if role not in {"system", "developer"} and layer not in {
            "system",
            "platform",
            "provider",
            "contract",
            "project",
            "profile",
            "tools",
            "instructions",
            "package",
        }:
            continue
        stable.append(
            {
                "role": role,
                "layer": layer,
                "content": msg.get("content"),
            }
        )
    canonical = json.dumps(stable, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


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
    cost_source: str = "unknown"
    provider_reported_cost_usd: float | None = None
    prompt_id: str = ""
    prompt_version: str = ""
    prompt_fingerprint: str = ""
    run_id: str = ""
    prefix_fingerprint: str = ""
    reservation_id: str = ""
    reserved_cost_usd: float | None = None
    budget_charge_usd: float | None = None
    embedding_dims: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CallPort:
    """Instrument provider.complete / provider.stream near the gateway edge."""

    _records: list[CallRecord] = field(default_factory=list)
    _cost_usd_total: float = 0.0
    record_sink: Callable[[CallRecord], None] | None = None
    before_aux: Callable[..., dict[str, Any]] | None = None
    before_main: Callable[..., dict[str, Any]] | None = None
    _lock: Any = field(default_factory=RLock, repr=False)

    def _reserve(self, provider, messages, max_tokens, phase, kind, run_id, rate, **wire):
        if self.before_aux is not None and run_id is not None and kind == "aux":
            return self.before_aux(provider, messages, max_tokens, phase, run_id, rate)
        if self.before_main is not None and run_id is not None and kind in {"main", "retry"}:
            return self.before_main(provider, messages, max_tokens, phase, run_id, rate, **wire)
        return {}

    def records(self) -> list[CallRecord]:
        with self._lock:
            return list(self._records)

    def clear(self) -> None:
        with self._lock:
            self._records.clear()
            self._cost_usd_total = 0.0

    @property
    def cost_usd_total(self) -> float | None:
        with self._lock:
            return None if any(r.cost_usd is None for r in self._records) else float(self._cost_usd_total)

    def _accumulate(self, rec: CallRecord) -> None:
        # Journal failure is not a successful accounting receipt.
        if self.record_sink is not None and rec.run_id:
            self.record_sink(rec)
        with self._lock:
            self._records.append(rec)
            if rec.cost_usd is not None:
                self._cost_usd_total += float(rec.cost_usd)

    def summary(self) -> dict[str, Any]:
        by_phase: dict[str, int] = {}
        aux = 0
        main = 0
        embedding = 0
        errors = 0
        retries = 0
        ttfts: list[float] = []
        latencies: list[float] = []
        cache_read_total = 0
        cache_write_total = 0
        records = self.records()
        for r in records:
            by_phase[r.phase] = by_phase.get(r.phase, 0) + 1
            if not r.ok or r.error:
                errors += 1
            if r.kind == "retry" or r.attempt > 1:
                retries += 1
            if r.kind == "embedding" or r.phase.startswith("embed"):
                embedding += 1
            elif r.kind in {"aux"} or r.phase.startswith(
                ("title", "suggest", "extract", "compact", "classify", "rewrite", "verify")
            ):
                aux += 1
            elif r.kind == "main" or r.phase.startswith("main"):
                main += 1
            if r.ttft_ms is not None:
                ttfts.append(float(r.ttft_ms))
            if r.latency_ms is not None:
                latencies.append(float(r.latency_ms))
            if r.cache_read_tokens:
                cache_read_total += int(r.cache_read_tokens)
            if r.cache_write_tokens:
                cache_write_total += int(r.cache_write_tokens)
        local_cache: dict[str, Any] = {}
        try:
            from double_miroir.app.cache.local import (
                EMBED_CACHE,
                PARSE_CACHE,
                SUMMARY_CACHE,
                TOKEN_CACHE,
            )

            local_cache = {
                "summary": SUMMARY_CACHE.stats(),
                "embed": EMBED_CACHE.stats(),
                "token": TOKEN_CACHE.stats(),
                "parse": PARSE_CACHE.stats(),
            }
        except Exception:
            local_cache = {}

        def _p50(vals: list[float]) -> float | None:
            if not vals:
                return None
            ordered = sorted(vals)
            return round(ordered[len(ordered) // 2], 3)

        return {
            "calls": len(records),
            "main_calls": main,
            "aux_calls": aux,
            "embedding_calls": embedding,
            "error_calls": errors,
            "retry_calls": retries,
            "cost_usd_total": (sum(r.cost_usd for r in records) if all(r.cost_usd is not None for r in records) else None),
            "known_cost_usd_subtotal": sum(r.cost_usd for r in records if r.cost_usd is not None),
            "budget_charge_usd_total": sum(r.budget_charge_usd for r in records if r.budget_charge_usd is not None),
            "unknown_cost_calls": sum(r.cost_usd is None for r in records),
            "by_phase": by_phase,
            "ttft_ms_p50": _p50(ttfts),
            "latency_ms_p50": _p50(latencies),
            "cache_read_tokens_total": cache_read_total,
            "cache_write_tokens_total": cache_write_total,
            "local_cache": local_cache,
            "records": [r.to_dict() for r in records],
        }

    def record_embedding(
        self,
        *,
        provider: str,
        model: str,
        phase: str = "embedding",
        ok: bool = True,
        error: str = "",
        latency_ms: float | None = None,
        dims: int | None = None,
        cost_usd: float | None = None,
        run_id: UUID | None = None,
        attempt: int = 1,
        stub: bool = False,
    ) -> CallRecord:
        """Count embedding attempts (including local/stub) in the same ledger."""
        rec = CallRecord(
            phase=phase,
            provider=provider,
            model=model,
            endpoint="embeddings",
            kind="embedding",
            attempt=attempt,
            ok=ok,
            error=error,
            latency_ms=round(latency_ms, 3) if latency_ms is not None else None,
            embedding_dims=dims,
            input_tokens=None,
            output_tokens=None,
            quality="stub" if stub else "unknown",
            cost_usd=cost_usd if cost_usd is not None else (0.0 if stub else None),
            run_id=str(run_id) if run_id else "",
        )
        self._accumulate(rec)
        return rec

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
        reservation = self._reserve(provider, request.messages or [], request.max_tokens, phase, kind, run_id, rate, tools=request.tools, temperature=request.temperature, options=request.options)
        prefix_fp = stable_prefix_fingerprint(request.messages or [])
        t0 = time.perf_counter()
        err = ""
        ok = True
        result: CompletionResult | None = None
        try:
            result = provider.complete(request)
        except Exception as exc:  # noqa: BLE001 — recorded then re-raised
            ok = False
            err = type(exc).__name__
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
                kind=kind if attempt <= 1 else "retry",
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
                cost_source=nu.cost_source,
                provider_reported_cost_usd=nu.provider_reported_cost_usd,
                prompt_id=str(meta.get("prompt_id") or ""),
                prompt_version=str(meta.get("prompt_version") or ""),
                prompt_fingerprint=str(meta.get("prompt_fingerprint") or ""),
                run_id=str(run_id) if run_id else "",
                prefix_fingerprint=prefix_fp,
                **reservation,
            )
            self._accumulate(rec)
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
        reservation = self._reserve(provider, messages, stream_kwargs.get("max_tokens"), phase, kind, run_id, rate, tools=stream_kwargs.get("tools"), temperature=stream_kwargs.get("temperature"), options=stream_kwargs.get("options"))
        prefix_fp = stable_prefix_fingerprint(messages)
        t0 = time.perf_counter()
        ttft = None
        usage_raw: dict[str, Any] = {}
        recorded = False
        interrupted = False
        meta = prompt_meta or {}

        def finish(ok, error=""):
            nonlocal recorded
            latency = (time.perf_counter() - t0) * 1000
            nu = normalize_usage(usage_raw, kind=kind, provider=pack.provider,
                                 model=pack.model, cost_per_1k=rate, latency_ms=latency, ttft_ms=ttft)
            rec = CallRecord(
                phase=phase, provider=pack.provider, model=pack.model, endpoint=endpoint,
                kind=kind if attempt <= 1 else "retry", attempt=attempt, ok=ok,
                interrupted=interrupted, error=error, latency_ms=round(latency, 3),
                ttft_ms=round(ttft, 3) if ttft is not None else None,
                input_tokens=nu.input_tokens, output_tokens=nu.output_tokens,
                reflection_tokens=nu.reflection_tokens, cache_read_tokens=nu.cache_read_tokens,
                cache_write_tokens=nu.cache_write_tokens, quality=nu.quality, cost_usd=nu.cost_usd,
                cost_source=nu.cost_source, provider_reported_cost_usd=nu.provider_reported_cost_usd,
                prompt_id=str(meta.get("prompt_id") or ""), prompt_version=str(meta.get("prompt_version") or ""),
                prompt_fingerprint=str(meta.get("prompt_fingerprint") or ""),
                run_id=str(run_id) if run_id else "", prefix_fingerprint=prefix_fp, **reservation)
            recorded = True  # Never write a second receipt if the sink fails.
            self._accumulate(rec)
            return rec

        try:
            for chunk in provider.stream(messages, cancel_check=cancel_check, **stream_kwargs):
                if ttft is None and (chunk.text or chunk.tool_calls) and not chunk.internal:
                    ttft = (time.perf_counter() - t0) * 1000
                if chunk.usage:
                    usage_raw.update(chunk.usage)
                if cancel_check and cancel_check():
                    interrupted = True
                if chunk.done:
                    yield chunk, finish(not interrupted, "cancelled" if interrupted else "")
                    return
                yield chunk, None
            interrupted = True
            finish(False, "stream_ended_without_terminal")
        except BaseException as exc:
            if not recorded:
                interrupted = True
                finish(False, type(exc).__name__)
            raise
