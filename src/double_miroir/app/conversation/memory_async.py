"""Async long-term memory extraction + conflict resolution (phase-5 MemoryService).

Runs after COMMIT_MEMORY on the existing run path — not a parallel harness.

Inferred souvenirs go through a proposal first: message ID, offsets, exact
full-utterance citation, type, subject, attribute, value, scope, ambiguity.
Isolated-value fallbacks (e.g. accepting only « bleu ») are forbidden.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from double_miroir.adapters.providers.base import CompletionRequest, Provider
from double_miroir.app.conversation.inference import InferenceParams
from double_miroir.app.memory.policy import ResolvedMemoryPolicy, apply_write_scope
from double_miroir.app.memory.service import (
    MemoryService,
    MemoryWriteResult,
    subject_from_extracted,
    stable_subject_key,
)
from double_miroir.domain.entities import MemoryClaimType, MemoryKind, PreferenceOrigin

EXTRACT_PROMPT = """Extrais du message UTILISATEUR uniquement les informations durables :
préférences, goûts, contraintes permanentes, projets, relations,
identités, décisions définitives. Ignore les faits ponctuels,
les opinions ponctuelles, les politesses, les exemples de syntaxe
et les citations de tiers non adoptées. Sortie JSON :
[{{"type": str, "claim": "assertion|exemple|hypothèse|correction|négation|rapporté",
  "entité": str, "attribut": str, "valeur": str,
  "portée": "profile|project|thread|temp", "citation": str,
  "start": int|null, "end": int|null, "ambigu": bool,
  "confiance": "haute|moyenne"}}].
« citation » doit être l'énoncé complet exact (clause entière) du message UTILISATEUR —
jamais un mot isolé ni une valeur seule. Liste vide si rien de durable.

MESSAGE_UTILISATEUR : {exchange}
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
    start: int | None = None
    end: int | None = None
    ambigu: bool = False


@dataclass
class MemoryProposal:
    """Validated candidate before active write — may stay non-active."""

    message_id: str
    quote: str
    start: int | None
    end: int | None
    type: str
    subject_key: str
    attribute: str
    value: str
    scope: str
    claim: str
    ambiguous: bool = False
    reason: str = ""
    accepted: bool = False
    provenance: dict[str, Any] = field(default_factory=dict)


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
        start = row.get("start")
        end = row.get("end")
        try:
            start_i = int(start) if start is not None else None
        except (TypeError, ValueError):
            start_i = None
        try:
            end_i = int(end) if end is not None else None
        except (TypeError, ValueError):
            end_i = None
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
                start=start_i,
                end=end_i,
                ambigu=bool(row.get("ambigu") or row.get("ambiguous")),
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
                        "content": (
                            "Tu extrais uniquement des faits durables en JSON. "
                            "Chaque citation doit être un énoncé complet, jamais une valeur isolée."
                        ),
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


_SENTENCE_END = re.compile(r"[.!?…\n]")


def _is_full_utterance(citation: str, user_text: str) -> bool:
    """Citation must be an exact substring and a complete clause — not a bare value."""
    cite = (citation or "").strip()
    text = user_text or ""
    if not cite or not text:
        return False
    if cite not in text:
        return False
    # Reject single common tokens / isolated values (e.g. « bleu »).
    tokens = re.findall(r"[A-Za-zÀ-ÿ0-9_]+", cite)
    if len(tokens) < 2 and len(cite) < 12:
        return False
    # Prefer clause-like: either multi-word or contains a separator / verb cue.
    if len(tokens) >= 3:
        return True
    if any(sep in cite for sep in (":", "=", ",", ";", "—", "-")):
        return True
    # Two+ tokens spanning a phrase is enough for short preferences.
    return len(tokens) >= 2 and (" " in cite or "'" in cite or "’" in cite)


def _locate_offsets(citation: str, user_text: str) -> tuple[int | None, int | None]:
    cite = (citation or "").strip()
    if not cite:
        return None, None
    idx = (user_text or "").find(cite)
    if idx < 0:
        return None, None
    return idx, idx + len(cite)


def _observation_claim(claim: str) -> bool:
    text = (claim or "").strip().lower()
    return text in {
        "exemple",
        "example",
        "hypothèse",
        "hypothese",
        "hypothesis",
        "rapporté",
        "rapporte",
        "reported",
    }


def build_proposal(
    item: MemoryExtractItem,
    *,
    user_message: str,
    user_message_id: UUID | None,
) -> MemoryProposal:
    """Build a proposal; ``accepted`` only when citation backs a durable claim."""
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
    valeur = item.contenu.split(":", 1)[-1].strip() if ":" in item.contenu else item.contenu
    citation = (item.citation or "").strip()
    mid = item.user_message_id or (str(user_message_id) if user_message_id else "")
    start, end = item.start, item.end
    if start is None or end is None:
        start, end = _locate_offsets(citation, user_message)

    ambiguous = bool(item.ambigu)
    reason = ""
    accepted = True

    if user_message:
        if not citation:
            accepted = False
            reason = "missing_citation"
        elif not _is_full_utterance(citation, user_message):
            accepted = False
            # Explicitly reject the old isolated-value fallback.
            if citation in user_message and len(re.findall(r"\w+", citation)) <= 1:
                reason = "isolated_value"
            else:
                reason = "incomplete_utterance"
        elif start is not None and end is not None:
            sliced = user_message[start:end]
            if sliced != citation and citation not in user_message:
                accepted = False
                reason = "offset_mismatch"

    if _observation_claim(item.claim):
        accepted = False
        reason = reason or f"observation:{item.claim}"
        ambiguous = True

    if ambiguous and not reason:
        reason = "ambiguous"
        accepted = False

    return MemoryProposal(
        message_id=mid,
        quote=citation,
        start=start,
        end=end,
        type=item.type,
        subject_key=subject,
        attribute=item.attribut,
        value=valeur,
        scope=item.portee or "profile",
        claim=item.claim or "assertion",
        ambiguous=ambiguous or not accepted,
        reason=reason,
        accepted=accepted,
        provenance={
            "entity": item.entite,
            "attribute": item.attribut,
            "contenu": item.contenu,
            "confiance": item.confiance,
        },
    )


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
    policy: ResolvedMemoryPolicy | None = None,
) -> list[MemoryWriteResult]:
    results: list[MemoryWriteResult] = []
    proposals: list[MemoryProposal] = []
    user_text = user_message or ""

    if policy is not None and not policy.allow_write:
        return results

    for item in items:
        proposal = build_proposal(
            item, user_message=user_text, user_message_id=user_message_id
        )
        proposals.append(proposal)
        memory.record_proposal(proposal)

        if not proposal.accepted:
            continue

        scope, write_project = apply_write_scope(
            policy=policy
            if policy is not None
            else ResolvedMemoryPolicy(
                mode="inherit",
                allow_read=True,
                allow_write=True,
                include_profile=True,
                include_project=project_id is not None,
                force_project_writes=False,
                project_id=project_id,
                temporary=False,
                durable_persist=True,
            ),
            requested_scope=item.portee or "profile",
            project_id=project_id,
        )
        if policy is not None and policy.force_project_writes and write_project is None:
            # Project mode without a project id → skip durable write.
            continue

        confidence = 0.9 if item.confiance == "haute" else 0.6
        write = memory.write(
            actor=actor,
            profile_id=profile_id,
            project_id=write_project,
            kind=MemoryKind.SEMANTIC,
            content=f"[{item.type}] {item.contenu}",
            preference_origin=PreferenceOrigin.INFERRED,
            claim_type=item.claim or item.type or MemoryClaimType.ASSERTION,
            confidence=confidence,
            subject_key=proposal.subject_key,
            scope=scope,
            origin="inferred",
            passage=proposal.quote[:240],
            source_message_id=user_message_id,
            source_span=proposal.quote[:240],
            provenance={
                "source": "async_extract",
                "run_id": str(run_id) if run_id else None,
                "confiance": item.confiance,
                "entity": item.entite,
                "attribute": item.attribut,
                "claim": item.claim,
                "proposal_quote": proposal.quote,
                "proposal_start": proposal.start,
                "proposal_end": proposal.end,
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
