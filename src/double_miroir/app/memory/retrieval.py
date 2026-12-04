"""Local, inspectable recall expansion. No inference or external requests.

The small concept lexicon is a lexical aid, not a neural semantic model.
Unrelated questions receive no score. The optional neural index is separate.
"""
from __future__ import annotations

import re
import unicodedata

_GROUPS = (
    ("couleur", "color", "colour", "teinte", "coloris", "nuance"),
    ("theme", "thème", "theme", "apparence", "appearance", "palette"),
    ("langue", "language", "idiome", "linguistique"),
    ("fuseau", "timezone", "horaire", "time zone"),
    ("ville", "city", "residence", "résidence", "domicile", "habite"),
    ("metier", "métier", "profession", "occupation", "job"),
    ("preference", "préférence", "preference", "préféré", "prefere", "favorite", "favourite"),
    ("concis", "concise", "succinct", "bref", "brief"),
    ("indentation", "indent", "retrait"),
    ("database", "base de donnees", "base de données", "bdd", "sgbd"),
    ("deployment", "deploiement", "déploiement", "deploy", "hebergement", "hébergement"),
    ("documentation", "manuel", "manual", "guide"),
    ("decision", "décision", "choix", "choice"),
    ("deadline", "echeance", "échéance", "date limite"),
    ("budget", "cout", "coût", "cost", "price", "prix"),
)


def normalized(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(c))


def tokens(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]{3,}", normalized(text)))


def _matches(group, text: str) -> bool:
    norm = normalized(text)
    return any(re.search(r"(?<!\w)" + re.escape(normalized(term)) + r"(?:s|es)?(?!\w)", norm)
               for term in group)


def expand_terms(terms: list[str], *, limit: int = 32) -> list[str]:
    """Original terms first; finite, transparent bilingual synonym expansion."""
    out = list(dict.fromkeys(terms))
    for group in _GROUPS:
        if _matches(group, " ".join(terms)):
            for term in group:
                if " " not in term and term not in out:
                    out.append(term)
    return out[:limit]


def concept_score(query: str, text: str) -> float:
    groups = [g for g in _GROUPS if _matches(g, query)]
    if not groups:
        return 0.0
    hits = sum(_matches(g, text) for g in groups)
    # A preference cue alone is too generic to justify memory admission.
    if hits == 1 and _matches(_GROUPS[6], query) and _matches(_GROUPS[6], text):
        return 0.0
    return hits / len(groups) if hits else 0.0
