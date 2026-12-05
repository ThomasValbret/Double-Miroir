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
from double_miroir.app.prompt.catalog import MEMORY_EXTRACT_V1
from double_miroir.domain.entities import MemoryClaimType, MemoryKind, PreferenceOrigin

EXTRACT_PROMPT = MEMORY_EXTRACT_V1.content
# Note: catalog template already uses doubled braces where needed for .format.

# Cheap gate before spending an aux extract call (étape 8 / coût).
_DURABLE_SIGNAL = re.compile(
    r"(?ix)"
    r"("
    r"\b(souviens|souviens[- ]?toi|retiens|m[ée]morise|rappelle[- ]?toi|"
    r"remember|memorize|preference|pr[ée]f[eè]re|j['’]aime|je d[ée]teste|"
    r"toujours|jamais|d[ée]sormais|à partir de maintenant|"
    r"mon th[eè]me|ma langue|mon fuseau|je m['’]appelle|"
    r"je suis|j['’]habite|je travaille)\b"
    r"|"
    r"\b(th[eè]me|langue|indentation|fuseau|timezone|alias)\s*[:=]"
    r")",
)


def has_durable_memory_signal(text: str) -> bool:
    """True when the user turn likely carries a durable preference/fact to extract.

    Ordinary chit-chat ("tour banal N") must not trigger an extract aux call.
    """
    raw = (text or "").strip()
    if len(raw) < 8:
        return False
    if _DURABLE_SIGNAL.search(raw):
        return True
    # First-person durable attribute statements: "Mon X est Y" / "My X is Y".
    if re.search(
        r"(?i)\b(mon|ma|mes|my)\s+\w{3,}\s+(est|est\s+de|=|is|:)\s+\S+",
        raw,
    ):
        return True
    return False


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
    call_port: Any | None = None,
    run_id: UUID | None = None,
    strict: bool = False,
) -> list[MemoryExtractItem]:
    try:
        req = CompletionRequest(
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
                    "content": MEMORY_EXTRACT_V1.render(exchange=exchange),
                },
            ],
            temperature=params.temperature,
            max_tokens=params.max_tokens,
            response_format={"type": "json_object"},
        )
        if call_port is not None:
            result, _ = call_port.complete(
                provider,
                req,
                phase="extract",
                kind="aux",
                run_id=run_id,
                prompt_meta=MEMORY_EXTRACT_V1.meta(),
            )
        else:
            result = provider.complete(req)
        if strict:
            if result.tool_calls or result.finish_reason not in {"stop", "STOP"}:
                raise ValueError("Invalid memory completion")
            parsed = json.loads(result.text)
            if isinstance(parsed, dict):
                parsed = parsed.get("items")
            if not isinstance(parsed, list) or any(not isinstance(row, dict) for row in parsed):
                raise ValueError("Invalid memory extraction shape")
            items = _parse_items(json.dumps(parsed))
            if len(items) != len(parsed):
                raise ValueError("Invalid memory extraction items")
            return items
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
        if strict:
            raise
        return []


_SENTENCE_END = re.compile(r"[.!?…\n]")
_TOKEN_RE = re.compile(r"[A-Za-zÀ-ÿ0-9_]+")
_EXAMPLE_MARKERS = re.compile(
    r"\b(par\s+exemple|exemple|example|hypoth[eè]se|suppose|imaginons)\b",
    re.IGNORECASE,
)
_REPORTED_MARKERS = re.compile(
    r"\b((?:\w+\s+)?dit\s+que|selon|d['’]après|reported|apparemment)\b",
    re.IGNORECASE,
)
_LIGHT_STOP = frozenset(
    {
        "le",
        "la",
        "les",
        "un",
        "une",
        "des",
        "du",
        "de",
        "et",
        "ou",
        "à",
        "au",
        "aux",
        "en",
        "est",
        "sont",
        "pour",
        "avec",
        "dans",
        "sur",
        "par",
        "que",
        "qui",
        "ce",
        "se",
        "ne",
        "pas",
        "mon",
        "ma",
        "mes",
        "ton",
        "ta",
        "tes",
        "son",
        "sa",
        "ses",
        "je",
        "tu",
        "il",
        "elle",
        "nous",
        "vous",
        "ils",
        "elles",
        "me",
        "te",
        "lui",
        "y",
        "d",
        "l",
        "n",
        "m",
        "t",
        "s",
        "c",
        "qu",
        "ai",
        "as",
        "a",
        "avons",
        "avez",
        "ont",
        "suis",
        "es",
        "sommes",
        "êtes",
        "être",
        "etre",
    }
)


def _is_full_utterance(citation: str, user_text: str) -> bool:
    """Citation must be an exact substring and a complete clause — not a bare value."""
    cite = (citation or "").strip()
    text = user_text or ""
    if not cite or not text:
        return False
    if cite not in text:
        return False
    # Reject single common tokens / isolated values (e.g. « bleu »).
    tokens = _TOKEN_RE.findall(cite)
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


def _significant_tokens(text: str, *, min_len: int = 2) -> list[str]:
    out: list[str] = []
    for tok in _TOKEN_RE.findall((text or "").lower()):
        if len(tok) < min_len:
            continue
        if tok in _LIGHT_STOP:
            continue
        out.append(tok)
    return out


def _citation_supports_claim(
    *,
    citation: str,
    value: str,
    attribute: str = "",
) -> str | None:
    """Return a rejection reason when the citation does not support the claim.

    Exact full-utterance presence is not enough: the value (and useful attribute
    cues when needed) must be grounded in the quoted words.
    """
    cite = (citation or "").strip()
    if not cite:
        return "missing_citation"
    val = (value or "").strip()
    if not val:
        return "missing_value"

    cite_l = cite.lower()
    val_l = val.lower()
    if val_l and val_l in cite_l:
        return None

    val_toks = _significant_tokens(val_l, min_len=2)
    if not val_toks:
        return "unsupported_value" if val_l not in cite_l else None

    cite_toks = set(_TOKEN_RE.findall(cite_l))
    hits = [t for t in val_toks if t in cite_toks or t in cite_l]
    if not hits:
        return "unsupported_value"
    # Multi-token values need majority support (e.g. « bleu foncé »).
    if len(val_toks) >= 2 and len(hits) < max(1, (len(val_toks) + 1) // 2):
        return "unsupported_value"

    # Soft attribute gate when value is a single short token that could be
    # coincidental: require an attribute cue or preference framing.
    attr_toks = _significant_tokens(attribute or "", min_len=3)
    if len(val_toks) == 1 and len(val_toks[0]) <= 5 and attr_toks:
        if not any(a in cite_toks or a in cite_l for a in attr_toks):
            framing = (
                "préfèr",
                "prefer",
                "aime",
                "choix",
                "thème",
                "theme",
                "couleur",
                "indentation",
                "langue",
            )
            if not any(f in cite_l for f in framing):
                return "semantic_mismatch"
    return None


def _offsets_match(
    citation: str,
    user_text: str,
    start: int | None,
    end: int | None,
) -> bool:
    """Offsets must slice the exact citation; presence elsewhere is not enough."""
    if start is None or end is None:
        return True
    if start < 0 or end < 0 or start >= end or end > len(user_text or ""):
        return False
    return (user_text or "")[start:end] == citation


def build_proposal(
    item: MemoryExtractItem,
    *,
    user_message: str,
    user_message_id: UUID | None,
) -> MemoryProposal:
    """Build a proposal; ``accepted`` only when citation backs a durable claim.

    Model confidence never grants write permission — semantic support, offsets,
    and claim type do.
    """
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
    provided_offsets = start is not None and end is not None
    if not provided_offsets:
        start, end = _locate_offsets(citation, user_message)

    ambiguous = bool(item.ambigu)
    reason = ""
    accepted = True

    # Attributable extraction requires a real message id (not a blank placeholder).
    if not mid or mid in {"0", "null", "none", "undefined"}:
        accepted = False
        reason = "missing_message_id"

    if user_message and accepted:
        if not citation:
            accepted = False
            reason = "missing_citation"
        elif not _is_full_utterance(citation, user_message):
            accepted = False
            # Explicitly reject the old isolated-value fallback.
            if citation in user_message and len(_TOKEN_RE.findall(citation)) <= 1:
                reason = "isolated_value"
            else:
                reason = "incomplete_utterance"
        elif provided_offsets and not _offsets_match(
            citation, user_message, start, end
        ):
            # Citation may exist elsewhere in the message — still reject bad spans.
            accepted = False
            reason = "offset_mismatch"
        else:
            mismatch = _citation_supports_claim(
                citation=citation,
                value=valeur,
                attribute=item.attribut or "",
            )
            if mismatch:
                accepted = False
                reason = mismatch

    if _observation_claim(item.claim):
        accepted = False
        reason = reason or f"observation:{item.claim}"
        ambiguous = True
    elif citation and _EXAMPLE_MARKERS.search(citation):
        accepted = False
        reason = reason or "observation:exemple"
        ambiguous = True
    elif citation and _REPORTED_MARKERS.search(citation):
        # Reported speech without an explicit user adoption stays non-active.
        claim_l = (item.claim or "").strip().lower()
        if claim_l not in {"assertion", "correction", "négation", "negation", ""}:
            accepted = False
            reason = reason or "observation:rapporté"
            ambiguous = True
        elif claim_l in {"", "assertion"} and _REPORTED_MARKERS.search(citation):
            accepted = False
            reason = reason or "observation:rapporté"
            ambiguous = True

    # Confiance modèle ≠ permission d'écriture.
    if item.confiance == "haute" and not accepted:
        reason = reason or "confidence_insufficient"

    if ambiguous and not reason:
        reason = "ambiguous"
        accepted = False

    # Accepted proposals must carry concrete offsets for the full citation.
    if accepted and citation and (start is None or end is None):
        start, end = _locate_offsets(citation, user_message)
    if accepted and citation and (start is None or end is None):
        accepted = False
        reason = "missing_offsets"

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
    conversation_id: UUID | None = None,
    source_message_created_at: str | None = None,
    policy: ResolvedMemoryPolicy | None = None,
    multi_memory_family: str | None = None,
) -> list[MemoryWriteResult]:
    results: list[MemoryWriteResult] = []
    proposals: list[MemoryProposal] = []
    user_text = user_message or ""

    if policy is not None and (not policy.allow_write or not policy.durable_persist):
        return results

    for item in items:
        proposal = build_proposal(
            item, user_message=user_text, user_message_id=user_message_id
        )
        proposals.append(proposal)
        memory.record_proposal(proposal)

        if not proposal.accepted:
            continue
        # Never let a model fabricate the originating message identifier.
        if user_message_id is not None and proposal.message_id != str(user_message_id):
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

        if scope in {"thread", "temp"} and conversation_id is None:
            continue
        confidence = 0.9 if item.confiance == "haute" else 0.6
        typ = item.type.casefold().strip()
        kind = (MemoryKind.EPISODIC if typ in {"decision", "décision", "event", "événement", "evenement"}
                else MemoryKind.PROJECT if scope == "project"
                else MemoryKind.SEMANTIC)
        write = memory.write(
            actor=actor,
            profile_id=profile_id,
            project_id=write_project,
            conversation_id=conversation_id,
            kind=kind,
            content=f"[{item.type}] {item.contenu}",
            preference_origin=PreferenceOrigin.INFERRED,
            claim_type=item.claim or item.type or MemoryClaimType.ASSERTION,
            confidence=confidence,
            subject_key=(f"provider-{multi_memory_family}:"+":".join(proposal.subject_key.split(":")[-3:])
                         if multi_memory_family else proposal.subject_key),
            scope=scope,
            origin="inferred",
            passage=proposal.quote[:240],
            source_message_id=user_message_id,
            source_span=proposal.quote[:240],
            provenance={
                "source": "async_extract",
                **({"multi_memory_family":multi_memory_family} if multi_memory_family else {}),
                "source_message_created_at": source_message_created_at,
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
        # Confidence is not evidence that a contradiction has been resolved.
        # Explicit correction/negation follows the write state machine;
        # unresolved conflicts remain pending and are excluded from chat recall.
    return results
