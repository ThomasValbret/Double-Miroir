"""Async end-of-turn title + suggestions (queued after COMMIT_MEMORY).

Default path uses a local title; aux title/suggestions only when explicitly enabled.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from double_miroir.adapters.providers.base import CompletionRequest, Provider
from double_miroir.app.conversation.inference import InferenceParams
from double_miroir.app.prompt.catalog import SUGGESTIONS_V1, TITLE_V1

TITLE_PROMPT = TITLE_V1.content
SUGGESTIONS_PROMPT = SUGGESTIONS_V1.content


@dataclass(frozen=True)
class PostprocessResult:
    title: str
    suggestions: list[str]
    title_source: str = "aux"
    prompt_meta: dict[str, str] | None = None


def _lines(text: str) -> list[str]:
    out: list[str] = []
    for raw in text.splitlines():
        line = raw.strip().lstrip("-•*0123456789. ").strip()
        if line:
            out.append(line[:60])
    return out


def generate_title(
    provider: Provider,
    *,
    exchange: str,
    params: InferenceParams,
    call_port: Any | None = None,
    run_id: Any | None = None,
    strict: bool = False,
) -> tuple[str, dict[str, str]]:
    prompt = TITLE_V1.render(exchange=exchange)
    meta = TITLE_V1.meta()
    try:
        req = CompletionRequest(
            messages=[
                {"role": "system", "content": "Tu titres des conversations."},
                {"role": "user", "content": prompt},
            ],
            temperature=params.temperature,
            max_tokens=min(80, params.max_tokens),
        )
        if call_port is not None:
            title_res, _ = call_port.complete(
                provider,
                req,
                phase="title",
                kind="aux",
                run_id=run_id,
                prompt_meta=meta,
            )
        else:
            title_res = provider.complete(req)
        if strict and (title_res.tool_calls or title_res.finish_reason not in {"stop", "STOP"}):
            raise ValueError("Invalid title completion")
        title = (title_res.text or "").strip().splitlines()[0][:60]
    except Exception:
        if strict:
            raise
        title = (exchange.strip().splitlines() or ["Conversation"])[0][:60]
    return title or "Conversation", meta


def generate_suggestions(
    provider: Provider,
    *,
    exchange: str,
    params: InferenceParams,
    suggestion_count: int = 3,
    call_port: Any | None = None,
    run_id: Any | None = None,
    strict: bool = False,
) -> tuple[list[str], dict[str, str]]:
    prompt = SUGGESTIONS_V1.render(n=suggestion_count, exchange=exchange)
    meta = SUGGESTIONS_V1.meta()
    try:
        req = CompletionRequest(
            messages=[
                {"role": "system", "content": "Tu proposes des suites de conversation."},
                {"role": "user", "content": prompt},
            ],
            temperature=params.temperature,
            max_tokens=params.max_tokens,
        )
        if call_port is not None:
            sug_res, _ = call_port.complete(
                provider,
                req,
                phase="suggestions",
                kind="aux",
                run_id=run_id,
                prompt_meta=meta,
            )
        else:
            sug_res = provider.complete(req)
        if strict and (sug_res.tool_calls or sug_res.finish_reason not in {"stop", "STOP"}):
            raise ValueError("Invalid suggestions completion")
        suggestions = _lines(sug_res.text)[:suggestion_count]
    except Exception:
        if strict:
            raise
        suggestions = []
    return suggestions, meta


def generate_title_and_suggestions(
    provider: Provider,
    *,
    exchange: str,
    params: InferenceParams,
    suggestion_count: int = 3,
    want_title: bool = True,
    want_suggestions: bool = True,
    call_port: Any | None = None,
    run_id: Any | None = None,
    strict: bool = False,
) -> PostprocessResult:
    title = ""
    suggestions: list[str] = []
    meta: dict[str, str] = {}
    if want_title:
        title, meta = generate_title(
            provider, exchange=exchange, params=params, call_port=call_port, run_id=run_id, strict=strict
        )
    if want_suggestions:
        suggestions, smeta = generate_suggestions(
            provider,
            exchange=exchange,
            params=params,
            suggestion_count=suggestion_count,
            call_port=call_port,
            run_id=run_id,
            strict=strict,
        )
        meta = smeta if not meta else meta
    return PostprocessResult(
        title=title or "Conversation",
        suggestions=suggestions,
        title_source="aux" if want_title else "skipped",
        prompt_meta=meta or None,
    )
