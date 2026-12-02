"""Async long-term memory extraction + conflict resolution (phase-5 MemoryService).

Runs after COMMIT_MEMORY on the existing run path — not a parallel harness.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from double_miroir.adapters.providers.base import CompletionRequest, Provider
from double_miroir.app.conversation.inference import InferenceParams
from double_miroir.app.memory.service import MemoryService, MemoryWriteResult
from double_miroir.domain.entities import MemoryKind, PreferenceOrigin

EXTRACT_PROMPT = """Extrais de l'échange suivant uniquement les informations durables :
préférences, goûts, contraintes permanentes, projets, relations,
identités, décisions définitives. Ignore les faits ponctuels,
les opinions ponctuelles et les politesses. Sortie JSON :
[{{"type": str, "contenu": str, "confiance": "haute|moyenne"}}].
Liste vide si rien de durable.

ECHANGE : {exchange}
"""
# Note: doubled braces above are for str.format.


@dataclass(frozen=True)
class MemoryExtractItem:
    type: str
    contenu: str
    confiance: str = "moyenne"


def _parse_items(text: str) -> list[MemoryExtractItem]:
    text = text.strip()
    data: Any
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\[.*\]", text, flags=re.DOTALL)
        if not match:
            return []
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return []
    if not isinstance(data, list):
        return []
    out: list[MemoryExtractItem] = []
    for row in data:
        if not isinstance(row, dict):
            continue
        contenu = str(row.get("contenu") or "").strip()
        if not contenu:
            continue
        conf = str(row.get("confiance") or "moyenne")
        if conf not in {"haute", "moyenne"}:
            conf = "moyenne"
        out.append(
            MemoryExtractItem(
                type=str(row.get("type") or "fait"),
                contenu=contenu,
                confiance=conf,
            )
        )
    return out


def extract_memories(
    provider: Provider,
    *,
    exchange: str,
    params: InferenceParams,
) -> list[MemoryExtractItem]:
    try:
        result = provider.complete(
            CompletionRequest(
                messages=[
                    {
                        "role": "system",
                        "content": "Tu extrais uniquement des faits durables en JSON.",
                    },
                    {
                        "role": "user",
                        "content": EXTRACT_PROMPT.format(exchange=exchange),
                    },
                ],
                temperature=params.temperature,
                max_tokens=params.max_tokens,
                response_format={"type": "json_object"},
            )
        )
        # Model may return a bare list or {"items": [...]}.
        text = result.text.strip()
        if text.startswith("{"):
            try:
                obj = json.loads(text)
                if isinstance(obj, dict) and "items" in obj:
                    text = json.dumps(obj["items"])
                elif isinstance(obj, dict) and all(
                    k in obj for k in ("type", "contenu")
                ):
                    text = json.dumps([obj])
            except json.JSONDecodeError:
                pass
        return _parse_items(text)
    except Exception:
        return []


def commit_extracted(
    memory: MemoryService,
    *,
    actor: UUID,
    profile_id: UUID,
    project_id: UUID | None,
    items: list[MemoryExtractItem],
    run_id: UUID | None = None,
) -> list[MemoryWriteResult]:
    results: list[MemoryWriteResult] = []
    for item in items:
        confidence = 0.9 if item.confiance == "haute" else 0.6
        write = memory.write(
            actor=actor,
            profile_id=profile_id,
            project_id=project_id,
            kind=MemoryKind.SEMANTIC,
            content=f"[{item.type}] {item.contenu}",
            preference_origin=PreferenceOrigin.INFERRED,
            confidence=confidence,
            # Subject key is type-scoped (value-independent) so corrections collide.
            subject_key=f"inferred:{item.type}",
            provenance={
                "source": "async_extract",
                "run_id": str(run_id) if run_id else None,
                "confiance": item.confiance,
                "source_span": item.contenu[:120],
            },
        )
        results.append(write)
        # Auto-resolve when the new version clearly continues the same subject
        # and confidence is haute — otherwise leave PENDING_RESOLUTION.
        if write.pending_resolution and item.confiance == "haute":
            memory.resolve_contradiction(actor=actor, winner_id=write.item.id)
    return results
