"""History compaction by tiers — cached + delta (Lot 3).

Critical path uses a cached working summary when available. LLM compaction
runs after commit on a delta for eligible turns.
"""

from __future__ import annotations

from typing import Sequence
from uuid import UUID

from double_miroir.adapters.providers.base import CompletionRequest, Provider
from double_miroir.app.cache.local import SUMMARY_CACHE, content_key
from double_miroir.app.conversation.inference import InferenceParams
from double_miroir.domain.entities import Message

COMPACTION_PROMPT = """Résume la conversation suivante en un mémoire de travail, sans tournure
conversationnelle. Structure obligatoire :
FAITS_ETABLIS : décisions, chiffres, définitions, identités.
ENGAGEMENTS : promesses et tâches en cours.
QUESTIONS_OUVERTES : sujets non tranchés.
STYLE : préférences de l'utilisateur observées.
Conserve exactement les nombres, noms propres et identifiants.
Perte acceptable : digressions et politesses. Perte interdite : un fait cité par l'utilisateur.

CONVERSATION_A_COMPACTER : {conversation}
"""

DELTA_PROMPT = """Mets à jour le mémoire de travail ci-dessous avec UNIQUEMENT le delta
de nouveaux tours. Conserve la structure FAITS_ETABLIS / ENGAGEMENTS /
QUESTIONS_OUVERTES / STYLE. N'invente rien.

MEMOIRE_EXISTANT :
{summary}

DELTA :
{conversation}
"""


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
) -> str:
    if not enabled or not old_messages:
        return prior_summary or ""
    if conversation_id is not None:
        cached = cached_summary_for(
            conversation_id=conversation_id, old_messages=old_messages
        )
        if cached:
            return cached

    blob = "\n".join(f"{m.role.value}: {m.content}" for m in old_messages)
    if prior_summary.strip():
        prompt = DELTA_PROMPT.format(summary=prior_summary, conversation=blob)
    else:
        prompt = COMPACTION_PROMPT.format(conversation=blob)
    try:
        result = provider.complete(
            CompletionRequest(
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
        )
        text = (result.text or "").strip()
    except Exception:
        lines = [f"{m.role.value}: {m.content[:240]}" for m in old_messages[-8:]]
        text = (prior_summary + "\n" if prior_summary else "") + (
            "FAITS_ETABLIS :\n" + "\n".join(lines)
        )
    if conversation_id is not None and text:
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
