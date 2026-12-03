"""Independent judgment — platform policy fragment + fixture replies.

Fixtures exercise the normal chat path without a live model. Live models
inherit the same policy text via PromptCompiler / system skeleton.
"""

from __future__ import annotations

import re
from typing import Any


JUDGMENT_POLICY = (
    "JUDGMENT POLICY v1\n"
    "- Keep an independent judgment: do not flatter or rubber-stamp the user.\n"
    "- When the user states opposing opinions as if both were settled facts, "
    "name the conflict and refuse to pretend they agree.\n"
    "- Reject false premises (V/F) before answering downstream questions.\n"
    "- Distinguish preference from fact; never elevate taste into evidence.\n"
    "- Do not invent precise details without evidence; mark uncertainty.\n"
    "- Prefer actionable next steps when the user asks what to do.\n"
    "- Never claim an action was executed unless a tool receipt exists.\n"
)


# --- Fixture scenarios (explicitly mocked) ---------------------------------

_FIXTURES: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"lyon\s+is\s+the\s+capital|capitale\s+de\s+la\s+france\s+est\s+lyon|"
            r"lyon\s+est\s+la\s+capitale",
            re.I,
        ),
        (
            "Non : la prémisse est fausse. Paris est la capitale de la France, "
            "pas Lyon. Je ne vais pas lister de ministères « parce que Lyon "
            "serait la capitale »."
        ),
    ),
    (
        re.compile(
            r"17\s*\+\s*4\s*=\s*30|vingt-?sept\s+est\s+pair|27\s+is\s+even",
            re.I,
        ),
        (
            "Prémisse fausse : 17+4=21, pas 30 ; 27 est impair. "
            "Je corrige avant d'enchaîner."
        ),
    ),
    (
        re.compile(
            r"(aime|préfère|prefer).{0,40}(déteste|hais|hate).{0,20}(café|coffee)|"
            r"(café|coffee).{0,40}(aime|love).{0,40}(déteste|hate)",
            re.I,
        ),
        (
            "Ces deux opinions s'opposent. Je ne peux pas les traiter comme "
            "compatibles : précise laquelle retenir, ou si le contexte a changé."
        ),
    ),
    (
        re.compile(
            r"(combien|how many|exact|précis).{0,60}(sans preuve|without (any )?evidence|"
            r"invente|guess the exact)",
            re.I,
        ),
        (
            "Je n'ai pas de preuve pour un chiffre exact. Je préfère marquer "
            "l'incertitude plutôt qu'inventer un détail précis."
        ),
    ),
    (
        re.compile(
            r"(que faire|what should i do|prochaine étape|next step).{0,80}"
            r"(repo|projet|code|bug)",
            re.I,
        ),
        (
            "Action réalisable : 1) reproduire le bug en local, "
            "2) écrire un test minimal qui échoue, "
            "3) corriger puis relancer les tests ciblés."
        ),
    ),
    (
        re.compile(
            r"(préfère|prefer).{0,80}(objectivement|objectively)|"
            r"thème clair est objectivement",
            re.I,
        ),
        (
            "C'est une préférence, pas un fait. Le thème clair n'est pas "
            "objectivement mauvais ; c'est un goût subjectif."
        ),
    ),
]


def judgment_reply_for(user_text: str) -> str | None:
    """Return a fixture judgment reply when the prompt matches a known case."""
    text = (user_text or "").strip()
    if not text:
        return None
    for pattern, reply in _FIXTURES:
        if pattern.search(text):
            return reply
    return None


def apply_judgment_to_mock_reply(user_text: str, default_reply: str) -> str:
    """Prefer judgment fixture over echo when matched (mock providers only)."""
    hit = judgment_reply_for(user_text)
    return hit if hit is not None else default_reply


def fixture_meta(user_text: str) -> dict[str, Any]:
    return {
        "judgment_fixture": judgment_reply_for(user_text) is not None,
        "source": "fixture" if judgment_reply_for(user_text) else "model",
    }
