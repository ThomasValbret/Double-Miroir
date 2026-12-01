"""History compaction by tiers — used during CONTEXTUALIZE via the gateway."""

from __future__ import annotations

from typing import Sequence

from double_miroir.adapters.providers.base import CompletionRequest, Provider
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


def compact_history(
    provider: Provider,
    *,
    old_messages: Sequence[Message],
    params: InferenceParams,
    enabled: bool = True,
) -> str:
    if not enabled or not old_messages:
        return ""
    blob = "\n".join(f"{m.role.value}: {m.content}" for m in old_messages)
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
        return (result.text or "").strip()
    except Exception:
        # Fallback: truncated factual join (still better than dropping facts silently).
        lines = [f"{m.role.value}: {m.content[:240]}" for m in old_messages[-8:]]
        return "FAITS_ETABLIS :\n" + "\n".join(lines)
