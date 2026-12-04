"""Per-turn context manifest — what was admitted into the assembly."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from double_miroir.domain.entities import ContextAssembly


def build_context_manifest(
    *,
    assembly: ContextAssembly,
    generation: dict[str, Any],
    compaction_summary: str = "",
    compaction_version: int | None = None,
    compaction_fingerprint: str = "",
    memory_ids: list[UUID] | None = None,
    transcript_snapshot: dict[str, Any] | None = None,
    provider_request_hash: str = "",
    prepared_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Structured, journal-friendly manifest for one turn.

    Never copies secrets or private reasoning — only hashes, budgets, ids.
    """
    blocks = []
    for b in assembly.blocks:
        blocks.append(
            {
                "bucket": b.bucket.value,
                "tokens": int(b.token_estimate or 0),
                "untrusted": bool(b.untrusted),
                "memory_id": str(b.memory_id) if b.memory_id else None,
                "artifact_id": str(b.artifact_id) if b.artifact_id else None,
                "artifact_version": b.artifact_version,
                "source_id": str(b.source_id) if b.source_id else None,
                "span_id": str(b.span_id) if b.span_id else None,
                "message_id": b.provenance.get("message_id"),
                "attachment_id": b.provenance.get("attachment_id"),
                "chars": len(b.content or ""),
            }
        )
    snap = transcript_snapshot or {}
    prepared = dict(prepared_body or {})
    return {
        "assembly_hash": assembly.assembly_hash,
        "provider_request_hash": provider_request_hash,
        "tokens_used": dict(assembly.tokens_used or {}),
        "token_budget": {
            "instructions": assembly.token_budget.instructions,
            "tools": assembly.token_budget.tools,
            "evidence": assembly.token_budget.evidence,
            "memory": assembly.token_budget.memory,
            "history": assembly.token_budget.history,
            "artifacts": assembly.token_budget.artifacts,
            "output_reserve": assembly.token_budget.output_reserve,
        },
        "generation": dict(generation or {}),
        "compaction": {
            "chars": len(compaction_summary or ""),
            "version": compaction_version,
            "fingerprint": compaction_fingerprint,
        },
        "memory_ids": [str(x) for x in (memory_ids or [])],
        "transcript": {
            "message_ids": list(snap.get("message_ids") or []),
            "user_message_id": snap.get("user_message_id"),
            "history_count": snap.get("history_count"),
            "attachment_ids": list(snap.get("attachment_ids") or []),
        },
        "blocks": blocks,
        "decision_log": list(assembly.decision_log or [])[:32],
        "prepared_body": prepared,
        "measure_quality": prepared.get("measure_quality")
        or (generation or {}).get("measure_quality")
        or "",
    }
