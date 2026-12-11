"""Loss-aware reconstruction of native tool continuations.

The original observations stay in the run journal and working memory.
Only the model-facing projection is compacted; native tool IDs, arguments,
Gemini signatures, order and the original user/system messages stay intact.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from double_miroir.adapters.providers.base import ToolCallDelta
from double_miroir.adapters.providers.tool_dialect import continuation_after_tools
from double_miroir.app.tools.wire import observation_for_model

READ_TOOL = "observation.read"
# Never archive memory or attachment reads for later bypass of their own ACLs.
# These can still be handled by the normal scoped readers.
REPLAYABLE = frozenset({
    "search.cited", "research.deep", "research.status", "research.evidence",
    "workspace.read", "workspace.list", "workspace.write", "workspace.modify",
    "code.exec", "host.command", READ_TOOL,
})


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def observation_text(obs: dict[str, Any]) -> str:
    return _dump(observation_for_model(obs))


def observation_ref(obs: dict[str, Any]) -> str:
    return hashlib.sha256(observation_text(obs).encode("utf-8")).hexdigest()


def read_observation(
    observations: list[dict[str, Any]], ref: str, *, offset: int = 0, limit: int = 4000,
) -> dict[str, Any]:
    """The caller must first check the host-owned run identity."""
    if offset < 0:
        return {"ok": False, "error": "invalid_offset", "untrusted": True}
    for obs in observations:
        if obs.get("tool") not in REPLAYABLE or observation_ref(obs) != ref:
            continue
        text = observation_text(obs)
        if offset > len(text):
            return {"ok": False, "error": "invalid_offset", "untrusted": True}
        end = min(len(text), offset + max(1, min(8000, limit)))
        return {"ok": True, "untrusted": True, "observation_ref": ref,
                "tool": obs.get("tool"), "offset": offset, "end": end,
                "total_chars": len(text), "next_offset": end if end < len(text) else None,
                "text": text[offset:end], "encoding": "json_excerpt"}
    return {"ok": False, "untrusted": True, "refused": True,
            "error": "observation_not_found_or_not_authorized"}


def _reference(obs: dict[str, Any], query: str) -> dict[str, Any]:
    projected = observation_for_model(obs)
    text = observation_text(obs)
    words = set(re.findall(r"[^\W_]{3,}", query.casefold()))
    # Excerpts are exact, labelled and reversible by offset; never pretend
    # to be a complete result or a model-generated factual summary.
    windows = [(i, text[i:i+500]) for i in range(0, len(text), 500)]
    ranked = sorted(windows, key=lambda x: (
        -len(words & set(re.findall(r"[^\W_]{3,}", x[1].casefold()))), x[0]))
    excerpts = sorted({0: text[:500], **{i: t for i, t in ranked[:1]}}.items())
    output = projected.get("output") or {}
    if not isinstance(output, dict):
        output = {}
    status = {k: output[k] for k in ("ok", "status", "exit_code", "error", "reason",
                                     "refused", "demo_limited", "timed_out", "cancelled")
              if k in output}
    result = {k: projected[k] for k in ("tool", "call_id", "receipt_id", "ok",
                                        "refused", "error", "untrusted") if k in projected}
    result.update(output=status, observation_ref=observation_ref(obs),
                  observation_compacted=True, total_chars=len(text),
                  excerpts=[{"offset": i, "text": t} for i, t in excerpts],
                  retrieval="observation-read; pass observation_ref and offset")
    return result


def reconstruct(
    pack: Any, base: list[dict[str, Any]], batches: list[dict[str, Any]], *,
    query: str, target_chars: int, allow_references: bool,
    permitted_refs: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Rebuild the wire transcript from immutable inputs, retaining newest batch.

    Pressure only: large older observations may become compact references.
    If no safe reduction is available the normal budget gate must refuse.
    """
    def render(rows):
        messages = list(base)
        for batch in rows:
            messages += continuation_after_tools(
                pack, tool_calls=[ToolCallDelta(**x) for x in batch["calls"]],
                observations=batch["observations"])
        return messages

    rows = [{"calls": b["calls"], "observations": list(b["observations"])} for b in batches]
    messages = render(rows)
    refs: list[str] = []
    if not allow_references or len(_dump(messages)) <= target_chars:
        return messages, refs
    words = set(re.findall(r"[^\W_]{3,}", query.casefold()))
    candidates = []
    for bi, batch in enumerate(rows[:-1]):
        for oi, obs in enumerate(batch["observations"]):
            if obs.get("tool") not in REPLAYABLE:
                continue
            if permitted_refs is not None and observation_ref(obs) not in permitted_refs:
                continue
            text = observation_text(obs)
            if len(text) < 2000:
                continue
            relevance = len(words & set(re.findall(r"[^\W_]{3,}", text.casefold())))
            candidates.append((relevance, bi, -len(text), oi))
    for _, bi, _, oi in sorted(candidates):
        obs = rows[bi]["observations"][oi]
        compact = _reference(obs, query)
        if len(_dump(compact)) >= len(observation_text(obs)):
            continue
        rows[bi]["observations"][oi] = compact
        refs.append(compact["observation_ref"])
        messages = render(rows)
        if len(_dump(messages)) <= target_chars:
            break
    return messages, refs


def final_synthesis_messages(messages: list[dict[str, Any]], reason: str) -> list[dict[str, Any]]:
    """One explicit host instruction for a tool-free final call.

    No native calls/results are manufactured, no new sources admitted, no
    previous instructions removed. Replace an earlier copy on reconstruction.
    """
    retained = [m for m in messages if m.get("layer") != "final_synthesis"]
    instruction = {
        "role": "system", "layer": "final_synthesis",
        "content": (
            "[HOST FINAL SYNTHESIS] No more tools are available. Answer now using only "
            "the admitted information and actual successful receipts. Do not emit tool "
            "calls, JSON tool arguments, a promise to continue later, or invented citations. "
            "Distinguish verified facts from candidates; acknowledge unresolved limits. "
            "Use the requested language and format. For a citation reproduce the exact "
            "registered claim immediately followed by its returned marker; otherwise omit it."
        ),
    }
    # Keep system messages ahead of data and native assistant/tool pairs.
    return [instruction, *retained]
