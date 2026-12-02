"""Product capability status surface for the UI.

Statuses:
- qualified — exercised on the real chat path with tests / live checks
- harness — wired in the single ReAct harness, may use local fixtures
- experimental — present but incomplete or demo-oriented
- unavailable — not branchable without a missing backend / secret
"""

from __future__ import annotations

import os
from typing import Any, Literal

CapabilityStatus = Literal["qualified", "harness", "experimental", "unavailable"]


def _env(*names: str) -> bool:
    return any(bool((os.environ.get(n) or "").strip()) for n in names)


def capability_catalog() -> list[dict[str, Any]]:
    openai = _env("OPENAI_API_KEY")
    gemini = _env("GEMINI_API_KEY", "GOOGLE_API_KEY")
    anthropic = _env("ANTHROPIC_API_KEY")
    mistral = _env("MISTRAL_API_KEY")
    web_search_backend = _env(
        "TAVILY_API_KEY", "BRAVE_SEARCH_API_KEY", "SERPER_API_KEY", "BING_SEARCH_API_KEY"
    )

    return [
        {
            "id": "chat.streaming",
            "label": "Chat + streaming SSE",
            "status": "qualified",
            "detail": "Exécuteur hors SSE, journal rejouable, UI corrélée par run_id.",
        },
        {
            "id": "context.unified",
            "label": "Contexte budgété unifié",
            "status": "qualified",
            "detail": "ContextBuilder → messages provider ; pas de double injection mémoire.",
        },
        {
            "id": "tools.loop",
            "label": "Boucle d’outils vérifiable",
            "status": "harness",
            "detail": "Dialectes OpenAI/Anthropic/Gemini ; corpus local pour search.cited.",
        },
        {
            "id": "memory.durable",
            "label": "Mémoire contrôlable",
            "status": "qualified",
            "detail": "Correction, oubli, index à l’écriture, export ; vecteurs process-local.",
        },
        {
            "id": "attachments",
            "label": "Pièces jointes",
            "status": "qualified",
            "detail": "Parse déterministe, tête+queue, segments, lien message→pièce.",
        },
        {
            "id": "canvas.code",
            "label": "Canvas code versionné",
            "status": "qualified",
            "detail": "Versions + diff injectés au tour suivant après édition.",
        },
        {
            "id": "ui.markdown",
            "label": "Rendu Markdown / code",
            "status": "harness",
            "detail": "Rendu client sûr (fences, inline, listes, citations [^n]).",
        },
        {
            "id": "ui.citations",
            "label": "Citations navigables",
            "status": "harness",
            "detail": "Refs structurées sur le message assistant ; panneau source.",
        },
        {
            "id": "transcript.lineage",
            "label": "Édition / régénération",
            "status": "harness",
            "detail": "Filiation parent/supersedes ; tours masqués conservés.",
        },
        {
            "id": "threads.search",
            "label": "Recherche de fils",
            "status": "harness",
            "detail": "Recherche lexicale ACL sur titres et messages.",
        },
        {
            "id": "providers.openai",
            "label": "Provider OpenAI",
            "status": "qualified" if openai else "unavailable",
            "detail": "Clé liée" if openai else "OPENAI_API_KEY manquante",
        },
        {
            "id": "providers.gemini",
            "label": "Provider Gemini",
            "status": "qualified" if gemini else "unavailable",
            "detail": "Clé liée" if gemini else "GEMINI/GOOGLE_API_KEY manquante",
        },
        {
            "id": "providers.anthropic",
            "label": "Provider Anthropic",
            "status": "unavailable" if not anthropic else "qualified",
            "detail": "ANTHROPIC_API_KEY refusée / absente — ne pas redemander.",
        },
        {
            "id": "providers.mistral",
            "label": "Provider Mistral",
            "status": "unavailable" if not mistral else "experimental",
            "detail": "MISTRAL_API_KEY absente" if not mistral else "Pack disponible",
        },
        {
            "id": "research.deep",
            "label": "Deep research",
            "status": "unavailable" if not web_search_backend else "experimental",
            "detail": (
                "Pas de backend web branchable (Tavily/Brave/Serper/Bing). "
                "Le harnais utilise des corpus synthétiques réservés aux démos."
                if not web_search_backend
                else "Backend web détecté — activer avec prudence (expérimental)."
            ),
            "demo_stub": not web_search_backend,
        },
        {
            "id": "multimodal.media",
            "label": "Image / ASR / TTS",
            "status": "experimental",
            "detail": "Stubs démo uniquement — pas de backend média live.",
            "demo_stub": True,
        },
        {
            "id": "connectors.oauth",
            "label": "Connecteurs OAuth",
            "status": "experimental",
            "detail": "Handles opaques + sync stub ; pas d’OAuth live.",
            "demo_stub": True,
        },
    ]


def capabilities_snapshot() -> dict[str, Any]:
    rows = capability_catalog()
    counts: dict[str, int] = {
        "qualified": 0,
        "harness": 0,
        "experimental": 0,
        "unavailable": 0,
    }
    for row in rows:
        counts[str(row["status"])] = counts.get(str(row["status"]), 0) + 1
    return {
        "capabilities": rows,
        "counts": counts,
        "legend": {
            "qualified": "Parcours réel testé / qualifié",
            "harness": "Branché sur le harnais unique, fixtures locales possibles",
            "experimental": "Présent mais incomplet ou démo",
            "unavailable": "Backend ou secret manquant — non branchable",
        },
    }
