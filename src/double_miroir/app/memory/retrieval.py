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


def history_requested(text: str) -> bool:
    q = normalized(text)
    if any(x in q for x in ("sans historique", "sans memoire", "ne consulte pas",
                            "do not recall", "without history")):
        return False
    return any(x in q for x in (
        "conversation precedente", "conversations precedentes", "ancienne conversation",
        "anciennes conversations", "nos conversations", "nos discussions",
        "notre discussion", "on en a parle", "nous en avons parle", "dernier echange",
        "previous conversation", "past conversations", "earlier conversation",
        "our previous discussion", "what did we discuss"))


def documents_requested(text: str) -> bool:
    q = normalized(text)
    return any(x in q for x in ("mes documents", "mon dossier", "ce dossier",
                                "documents du projet", "corpus", "my documents",
                                "project documents"))


def historical_excerpt(query: str, text: str, *, size: int = 1200) -> tuple[float, int, str]:
    from double_miroir.app.memory.service import useful_search_terms
    boilerplate = {"retrouve", "retrouver", "cherche", "recherche", "conversation",
                   "conversations", "precedente", "precedentes", "ancienne", "anciennes",
                   "discussion", "discussions", "echange", "echange", "previous",
                   "earlier", "past", "discuss", "recall", "rappelle", "parle"}
    terms = set(normalized(t) for t in useful_search_terms(query, max_terms=32)) - boilerplate
    if not terms:
        return 0.0, 0, ""
    best = (0.0, 0, "")
    # Exact windows, with overlap to retain context at a boundary.
    for offset in range(0, len(text), max(1, size // 2)):
        part = text[offset:offset+size]
        overlap = len(terms & tokens(part))
        semantic = concept_score(" ".join(terms), part)
        score = max(overlap / len(terms), semantic * 0.82)
        if score > best[0]:
            best = (score, offset, part)
    return best
