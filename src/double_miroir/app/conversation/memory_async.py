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
from double_miroir.app.memory.service import (
    MemoryService,
    MemoryWriteResult,
    subject_from_extracted,
    stable_subject_key,
)
from double_miroir.domain.entities import MemoryClaimType, MemoryKind, PreferenceOrigin

EXTRACT_PROMPT = """Extrais de l'échange suivant uniquement les informations durables :
préférences, goûts, contraintes permanentes, projets, relations,
identités, décisions définitives. Ignore les faits ponctuels,
les opinions ponctuelles et les politesses. Sortie JSON :
[{{"type": str, "claim": "assertion|exemple|hypothèse|correction|négation|rapporté",
  "entité": str, "attribut": str, "valeur": str,
  "portée": "profile|project|thread|temp", "citation": str, "confiance": "haute|moyenne"}}].
« citation » doit être un extrait exact du message UTILISATEUR.
Liste vide si rien de durable.

ECHANGE : {exchange}
"""
# Note: doubled braces above are for str.format.


@dataclass(frozen=True)
class MemoryExtractItem:
    type: str
    contenu: str
    confiance: str = "moyenne"
    entite: str = ""
    attribut: str = ""
    portee: str = "profile"
    citation: str = ""
    user_message_id: str = ""
    claim: str = "assertion"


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
        valeur = str(row.get("valeur") or row.get("contenu") or "").strip()
        if not valeur:
            continue
        conf = str(row.get("confiance") or "moyenne")
        if conf not in {"haute", "moyenne"}:
            conf = "moyenne"
        typ = str(row.get("type") or "fait")
        entite = str(row.get("entité") or row.get("entite") or typ).strip()
        attribut = str(row.get("attribut") or "").strip()
        if not attribut and ":" in valeur:
            attribut = valeur.split(":", 1)[0].strip()
        contenu = valeur if ":" in valeur or "=" in valeur else (
            f"{attribut}: {valeur}" if attribut else valeur
        )
        claim = str(
            row.get("claim") or row.get("claim_type") or typ or "assertion"
        ).strip()
        out.append(
            MemoryExtractItem(
                type=typ,
                contenu=contenu,
                confiance=conf,
                entite=entite,
                attribut=attribut,
                portee=str(row.get("portée") or row.get("portee") or "profile"),
                citation=str(row.get("citation") or "").strip(),
                user_message_id=str(row.get("user_message_id") or "").strip(),
                claim=claim,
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
    user_message: str = "",
    user_message_id: UUID | None = None,
) -> list[MemoryWriteResult]:
    results: list[MemoryWriteResult] = []
    user_text = user_message or ""
    for item in items:
        # Citation must appear in the user message when one is provided.
        citation = item.citation or item.contenu
        if user_text and citation and citation.strip() not in user_text:
            # Try attribute:value form or raw value alone.
            raw_val = item.contenu.split(":", 1)[-1].strip() if ":" in item.contenu else item.contenu
            if raw_val and raw_val not in user_text:
                continue
            citation = raw_val or citation

        if item.entite and item.attribut:
            subject = stable_subject_key(
                entity=item.entite,
                attribute=item.attribut,
                scope=item.portee or "profile",
                namespace="inferred",
            )
        else:
            subject = subject_from_extracted(
                typ=item.type, contenu=item.contenu, scope=item.portee or "profile"
            )
        confidence = 0.9 if item.confiance == "haute" else 0.6
        write = memory.write(
            actor=actor,
            profile_id=profile_id,
            project_id=project_id,
            kind=MemoryKind.SEMANTIC,
            content=f"[{item.type}] {item.contenu}",
            preference_origin=PreferenceOrigin.INFERRED,
            claim_type=item.claim or item.type or MemoryClaimType.ASSERTION,
            confidence=confidence,
            subject_key=subject,
            scope=item.portee or "profile",
            origin="inferred",
            passage=citation[:240],
            source_message_id=user_message_id,
            source_span=citation[:240],
            provenance={
                "source": "async_extract",
                "run_id": str(run_id) if run_id else None,
                "confiance": item.confiance,
                "entity": item.entite,
                "attribute": item.attribut,
                "claim": item.claim,
            },
        )
        if write.blocked:
            continue
        results.append(write)
        # Model confidence alone never auto-resolves over an explicit prior —
        # MemoryService.write already refuses inferred vs explicit overwrite.
        # Only auto-resolve pending inferred↔inferred with haute confiance.
        if (
            write.pending_resolution
            and item.confiance == "haute"
            and write.contradicted is not None
            and write.contradicted.preference_origin != PreferenceOrigin.EXPLICIT
        ):
            memory.resolve_contradiction(actor=actor, winner_id=write.item.id)
    return results
