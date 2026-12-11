"""Wire-name + host-identity helpers for the single tool harness.

Canonical tool ids stay dotted (``search.cited``, ``research.deep``). Wire
translation is collision-free and reversible. Host identity (run/profile/project)
is always injected by the host — model-supplied values are overwritten.
Absent optional fields stay absent (never ``null`` placeholders).
"""

from __future__ import annotations

import json
import re
from typing import Any
from uuid import UUID

from double_miroir.adapters.providers.base import ToolCallDelta

# Host-owned keys — never trusted from the model payload.
HOST_IDENTITY_KEYS = frozenset({"run_id", "profile_id", "project_id"})

# Canonical IDs use dots; provider names must satisfy the intersection of
# OpenAI, Anthropic and Gemini function-name grammars. Hyphens cannot occur
# inside canonical segments, which makes the substitution injective.
_CANONICAL_NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_WIRE_NAME = re.compile(r"^[a-z][a-z0-9_]*(-[a-z][a-z0-9_]*)+$")


def is_legal_wire_name(name: str) -> bool:
    return len(name) <= 64 and _WIRE_NAME.fullmatch(name) is not None


def to_wire_name(canonical: str) -> str:
    if not _CANONICAL_NAME.fullmatch(canonical):
        raise ValueError(f"illegal canonical tool name: {canonical!r}")
    wire = canonical.replace(".", "-")
    if not is_legal_wire_name(wire):
        raise ValueError(f"illegal wire name: {wire!r}")
    return wire


def from_wire_name(wire: str) -> str:
    if not is_legal_wire_name(wire):
        raise ValueError(f"illegal wire name: {wire!r}")
    return wire.replace("-", ".")


def assert_wire_roundtrip(name: str) -> str:
    wire = to_wire_name(name)
    back = from_wire_name(wire)
    if back != name.strip():
        raise ValueError(f"non-reversible wire translation for {name!r}")
    return wire


def omit_absent(payload: dict[str, Any]) -> dict[str, Any]:
    """Drop ``None`` values so absents remain absents (strict schemas stay green)."""
    return {k: v for k, v in payload.items() if v is not None}


def inject_host_identity(
    payload: dict[str, Any] | None,
    *,
    run_id: UUID,
    profile_id: UUID,
    project_id: UUID | None,
) -> dict[str, Any]:
    """Overwrite host identity; omit ``project_id`` when the thread has none."""
    out = dict(payload or {})
    # Strip any model-forged host keys first, then stamp authoritative values.
    for key in HOST_IDENTITY_KEYS:
        out.pop(key, None)
    out["run_id"] = str(run_id)
    out["profile_id"] = str(profile_id)
    if project_id is not None:
        out["project_id"] = str(project_id)
    return omit_absent(out)


def normalize_tool_arguments(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Provider-facing arg aliases → schema fields (``query`` → ``question``)."""
    out = dict(args)
    if tool_name == "research.deep":
        question = str(out.get("question") or "").strip()
        query = str(out.get("query") or "").strip()
        if not question and query:
            out["question"] = query
    if tool_name == "research.evidence":
        # Live GLM emits quoted decimal counts. Convert only a lossless,
        # bounded representation of this read-only display-size argument.
        # Other numeric fields, IDs, effects and malformed values still
        # pass through the strict schema gate unchanged.
        value = out.get("max_chars")
        if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,3}", value):
            number = int(value)
            if 1 <= number <= 8000:
                out["max_chars"] = number
    return out


def observation_for_model(observation: dict[str, Any]) -> dict[str, Any]:
    """Project execution receipts onto their model-facing contract.

    Keep full observations in the journal and receipt ledger; never send
    duplicated sandbox diagnostics, host paths or attachment parsing dumps.
    Preserve stdout/stderr, status, files, download IDs and publish errors.
    Non-execution observations retain their original contract.
    """
    if observation.get("observation_compacted"):
        return observation
    if observation.get("tool") not in {"code.exec", "host.command"}:
        return observation
    output = observation.get("output")
    if not isinstance(output, dict):
        return observation

    def select(row: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
        return {key: row[key] for key in keys if key in row}

    projected = select(output, (
        "ok", "status", "exit_code", "stdout", "stderr", "stdout_truncated",
        "stderr_truncated", "timed_out", "cancelled", "error", "reason",
        "refused", "untrusted", "demo_limited", "exec_count", "network_enabled",
        "run_id", "environment_id",
    ))
    generated = output.get("generated_code")
    if isinstance(generated, dict):
        projected["generated_code"] = select(generated, ("status", "backend", "demo_limited"))
    for name in ("files", "files_changed"):
        rows = output.get(name)
        if isinstance(rows, list):
            projected[name] = [
                select(row, ("path", "name", "mime", "byte_size", "digest"))
                for row in rows if isinstance(row, dict)
            ]
    assets = output.get("assets")
    if isinstance(assets, list):
        projected["assets"] = [
            select(row, ("id", "filename", "name", "content_type", "byte_size",
                         "content_hash", "parse_status", "ok", "error", "path",
                         "digest", "publish_failed"))
            for row in assets if isinstance(row, dict)
        ]
    projected["receipt_detail_omitted"] = True
    return {**observation, "output": projected}


def sourced_preload_message(observation: dict[str, Any]) -> dict[str, Any]:
    """Auto-run / preload results as sourced data — never native tool roles."""
    projected = observation_for_model(observation)
    payload = projected.get("output") or projected
    if projected is not observation:
        payload = {**payload, "receipt_id": observation.get("receipt_id"),
                   "call_id": observation.get("call_id")}
    blob = json.dumps(payload, ensure_ascii=False, default=str)
    tool = str(observation.get("tool") or "tool")
    return {
        "role": "user",
        "layer": "data",
        "content": (
            f"[SOURCED TOOL DATA — {tool} — not a native tool message]\n{blob}"
        ),
    }


def correlation_report(
    tool_calls: list[ToolCallDelta],
    observations: list[dict[str, Any]],
) -> dict[str, Any]:
    """Detect missing ids, duplicate ids, and orphan observations/calls."""
    call_ids = [(tc.id or "").strip() for tc in tool_calls]
    missing_call_ids = [i for i, cid in enumerate(call_ids) if not cid]
    seen: dict[str, int] = {}
    duplicate_call_ids: list[str] = []
    for cid in call_ids:
        if not cid:
            continue
        if cid in seen:
            if cid not in duplicate_call_ids:
                duplicate_call_ids.append(cid)
        else:
            seen[cid] = 1

    obs_ids = [
        str(o.get("call_id") or o.get("tool_call_id") or "").strip() for o in observations
    ]
    call_id_set = {c for c in call_ids if c}
    orphan_observations = [oid for oid in obs_ids if oid and oid not in call_id_set]
    unmatched_calls = [cid for cid in call_id_set if cid not in {o for o in obs_ids if o}]
    return {
        "missing_call_ids": missing_call_ids,
        "duplicate_call_ids": duplicate_call_ids,
        "orphan_observations": orphan_observations,
        "unmatched_calls": unmatched_calls,
        "ok": not (missing_call_ids or duplicate_call_ids or orphan_observations or unmatched_calls),
    }


def placeholder_differs_from_result(placeholder: str, result: str) -> bool:
    """Sentinel helper: a tool placeholder must not equal the real result body."""
    return (placeholder or "").strip() != (result or "").strip()
