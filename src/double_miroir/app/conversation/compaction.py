"""History compaction by tiers — cached + delta (Lot 3).

Critical path uses a cached working summary when available. LLM compaction
runs after commit on a delta for eligible turns.
"""

from __future__ import annotations

from typing import Any, Sequence
from uuid import UUID

from double_miroir.adapters.providers.base import CompletionRequest, Provider
from double_miroir.app.cache.local import SUMMARY_CACHE, content_key
from double_miroir.app.conversation.inference import InferenceParams
from double_miroir.app.prompt.catalog import COMPACTION_DELTA_V1, COMPACTION_V1
from double_miroir.domain.entities import Message

COMPACTION_PROMPT = COMPACTION_V1.content
DELTA_PROMPT = COMPACTION_DELTA_V1.content


def split_history(
    history: Sequence[Message],
    *,
    recent_keep: int,
    trigger_turns: int,
) -> tuple[list[Message], list[Message]]:
    """Return (old_to_compact, recent_keep_intact)."""
    items = list(history)
    if len(items) < trigger_turns:
        return [], items
    if recent_keep <= 0:
        return items, []
    return items[:-recent_keep], items[-recent_keep:]


def useful_compaction_delta(
    delta_ids: Sequence[str],
    *,
    recent_keep: int,
    min_delta: int | None = None,
) -> bool:
    """True when the uncovered suffix is large enough to justify a delta LLM call."""
    if not delta_ids:
        return False
    threshold = (
        int(min_delta)
        if min_delta is not None
        else max(2, int(recent_keep) // 2 or 2)
    )
    return len(delta_ids) >= threshold


def pending_compaction_ids(
    *,
    old_messages: Sequence[Message],
    prefix_ok: bool,
    exact_match: bool,
    delta_ids: Sequence[str],
    recent_keep: int,
    min_delta: int | None = None,
) -> list[str]:
    """Choose which message ids (if any) need a background compaction job.

    - Exact checkpoint match → nothing (no empty-suffix rewrite).
    - Prefix match → only a useful uncovered suffix.
    - No valid checkpoint → full old set (pressure path).
    """
    if not old_messages:
        return []
    if exact_match:
        return []
    if prefix_ok:
        ids = [str(x) for x in delta_ids if x]
        return ids if useful_compaction_delta(ids, recent_keep=recent_keep, min_delta=min_delta) else []
    return [str(m.id) for m in old_messages]


def _history_fingerprint(messages: Sequence[Message]) -> str:
    return content_key(
        *[(str(m.id), m.role.value, m.content) for m in messages],
        version="compact-v1",
    )


def cached_summary_for(
    *,
    conversation_id: UUID,
    old_messages: Sequence[Message],
) -> str:
    if not old_messages:
        return ""
    key = content_key(
        str(conversation_id),
        _history_fingerprint(old_messages),
        version="summary-v1",
    )
    hit = SUMMARY_CACHE.get(key)
    return str(hit) if isinstance(hit, str) else ""


def store_summary(
    *,
    conversation_id: UUID,
    old_messages: Sequence[Message],
    summary: str,
    profile_id: UUID | None = None,
) -> str:
    key = content_key(
        str(conversation_id),
        _history_fingerprint(old_messages),
        version="summary-v1",
    )
    tags = {f"conversation:{conversation_id}"}
    if profile_id:
        tags.add(f"profile:{profile_id}")
    SUMMARY_CACHE.set(key, summary, tags=tags)
    return key


def compact_history(
    provider: Provider,
    *,
    old_messages: Sequence[Message],
    params: InferenceParams,
    enabled: bool = True,
    prior_summary: str = "",
    conversation_id: UUID | None = None,
    profile_id: UUID | None = None,
    call_port: object | None = None,
    run_id: UUID | None = None,
    meta_out: dict[str, Any] | None = None,
    strict: bool = False,
    cache_result: bool = True,
) -> str:
    if not enabled or not old_messages:
        return prior_summary or ""
    if conversation_id is not None:
        cached = cached_summary_for(
            conversation_id=conversation_id, old_messages=old_messages
        )
        if cached:
            if meta_out is not None:
                meta_out["cache_hit"] = True
                meta_out["fallback"] = None
            return cached

    blob = "\n".join(f"{m.role.value}: {m.content}" for m in old_messages)
    if prior_summary.strip():
        tmpl = COMPACTION_DELTA_V1
        prompt = tmpl.render(summary=prior_summary, conversation=blob)
    else:
        tmpl = COMPACTION_V1
        prompt = tmpl.render(conversation=blob)
    fallback: str | None = None
    try:
        req = CompletionRequest(
            messages=[
                {
                    "role": "system",
                    "content": "Tu produis des résumés structurés de mémoire de travail.",
                },
                {"role": "user", "content": prompt},
            ],
            temperature=params.temperature,
            max_tokens=params.max_tokens,
        )
        if call_port is not None:
            result, _ = call_port.complete(  # type: ignore[attr-defined]
                provider,
                req,
                phase="compaction",
                kind="aux",
                run_id=run_id,
                prompt_meta=tmpl.meta(),
            )
        else:
            result = provider.complete(req)
        text = (result.text or "").strip()
        if not text or result.tool_calls or result.finish_reason not in {"stop", "STOP"}:
            raise ValueError("Invalid compaction completion")
    except Exception:
        if strict:
            raise
        lines = [f"{m.role.value}: {m.content[:240]}" for m in old_messages[-8:]]
        text = (prior_summary + "\n" if prior_summary else "") + (
            "FAITS_ETABLIS :\n" + "\n".join(lines)
        )
        fallback = "transcript"
    if meta_out is not None:
        meta_out["cache_hit"] = False
        meta_out["fallback"] = fallback
    if conversation_id is not None and text and cache_result and fallback is None:
        store_summary(
            conversation_id=conversation_id,
            old_messages=old_messages,
            summary=text,
            profile_id=profile_id,
        )
    return text


def local_title_from_exchange(exchange: str) -> str:
    """Cheap title without an aux model call (Lot 3)."""
    for line in (exchange or "").splitlines():
        cleaned = line.strip()
        if cleaned.upper().startswith("USER:"):
            cleaned = cleaned[5:].strip()
        if cleaned:
            return cleaned[:60]
    return "Conversation"
