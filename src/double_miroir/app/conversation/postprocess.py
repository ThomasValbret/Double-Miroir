"""Async end-of-turn title + suggestions (queued after COMMIT_MEMORY)."""

from __future__ import annotations

from dataclasses import dataclass

from double_miroir.adapters.providers.base import CompletionRequest, Provider
from double_miroir.app.conversation.inference import InferenceParams

SUGGESTIONS_PROMPT = """À partir du dernier échange, propose {n} suites de conversation que
l'utilisateur est susceptible de vouloir poser. Chaque suggestion :
maximum 60 caractères, dans sa langue, à la première personne de
l'utilisateur. Pas de suggestion factice. Sortie : liste seule.

ECHANGE : {exchange}
"""

TITLE_PROMPT = """Propose un titre court (max 60 caractères) pour cette conversation,
dans la langue de l'utilisateur. Sortie : le titre seul.

ECHANGE : {exchange}
"""


@dataclass(frozen=True)
class PostprocessResult:
    title: str
    suggestions: list[str]


def _lines(text: str) -> list[str]:
    out: list[str] = []
    for raw in text.splitlines():
        line = raw.strip().lstrip("-•*0123456789. ").strip()
        if line:
            out.append(line[:60])
    return out


def generate_title_and_suggestions(
    provider: Provider,
    *,
    exchange: str,
    params: InferenceParams,
    suggestion_count: int = 3,
) -> PostprocessResult:
    try:
        title_res = provider.complete(
            CompletionRequest(
                messages=[
                    {"role": "system", "content": "Tu titres des conversations."},
                    {
                        "role": "user",
                        "content": TITLE_PROMPT.format(exchange=exchange),
                    },
                ],
                temperature=params.temperature,
                max_tokens=min(80, params.max_tokens),
            )
        )
        title = (title_res.text or "").strip().splitlines()[0][:60]
    except Exception:
        title = (exchange.strip().splitlines() or ["Conversation"])[0][:60]

    try:
        sug_res = provider.complete(
            CompletionRequest(
                messages=[
                    {"role": "system", "content": "Tu proposes des suites de conversation."},
                    {
                        "role": "user",
                        "content": SUGGESTIONS_PROMPT.format(
                            n=suggestion_count, exchange=exchange
                        ),
                    },
                ],
                temperature=params.temperature,
                max_tokens=params.max_tokens,
            )
        )
        suggestions = _lines(sug_res.text)[:suggestion_count]
    except Exception:
        suggestions = []

    return PostprocessResult(title=title or "Conversation", suggestions=suggestions)
