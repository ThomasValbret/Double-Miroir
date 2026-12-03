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
    # Paid search APIs are optional; public-web backend needs no key.
    paid_web = _env(
        "TAVILY_API_KEY", "BRAVE_SEARCH_API_KEY", "SERPER_API_KEY", "BING_SEARCH_API_KEY"
    )
    offline = os.environ.get("DM_RESEARCH_OFFLINE", "0") == "1"
    stub_fallback = os.environ.get("DM_RESEARCH_STUB_FALLBACK", "0") == "1"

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
            "detail": (
                "IDs d’appel corrélés (2 appels ≠ 2× dernière obs) ; "
                "dialectes OpenAI/Anthropic/Gemini ; pièces + search.cited sourcé."
            ),
        },
        {
            "id": "effort.levels",
            "label": "Effort Auto / Rapide / Approfondi",
            "status": "harness",
            "detail": (
                "Mapping natif OpenAI reasoning_effort, Claude thinking budget, "
                "Gemini thinkingConfig ; Auto garde le modèle choisi."
            ),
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
            "detail": "Versions durables + pin persisté pour le tour suivant après édition.",
        },
        {
            "id": "code.exec",
            "label": "Exécution code confinée",
            "status": "qualified",
            "detail": (
                "code.exec dans le registre chat ; workspace R/W ; host.command "
                "allowlist ; réseau fermé par défaut ; assets enregistrés."
            ),
        },
        {
            "id": "assets.durable",
            "label": "Stockage pièces / artefacts",
            "status": "qualified",
            "detail": "Métadonnées PG + volume local pour octets ; aperçu / download / sauver au projet.",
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
            "status": (
                "experimental"
                if offline and stub_fallback
                else ("unavailable" if offline else "harness")
            ),
            "detail": (
                "Mode offline + stub fallback (démo) — ne pas présenter comme qualified."
                if offline and stub_fallback
                else (
                    "Recherche désactivée (DM_RESEARCH_OFFLINE=1)."
                    if offline
                    else (
                        "Backend public : DDG/Wiki/fetch/crawl. Pertinence auto. "
                        "Contexte compact (fact_ledger + for_llm) ; détail via "
                        "research.evidence. Citations SourceSpan. "
                        + (
                            "Clés Tavily/Brave optionnelles non requises."
                            if not paid_web
                            else "Clé search payante aussi détectée (optionnelle)."
                        )
                    )
                )
            ),
            "demo_stub": bool(offline and stub_fallback),
            "backend": "web_public" if not offline else ("stub_fallback" if stub_fallback else "off"),
        },
        {
            "id": "api.v1.turns",
            "label": "API /v1/turns",
            "status": "qualified",
            "detail": (
                "Jetons applicatifs révocables (empreinte serveur, secret une fois) ; "
                "tours idempotents ; état / annulation ; SSE rejouable ; résultat structuré."
            ),
        },
        {
            "id": "multimodal.vision",
            "label": "Vision native / OCR",
            "status": "harness",
            "detail": (
                "Parts image typées → vision native si pack.vision ; sinon OCR/texte. "
                "Harness pixels via mock-alpha ; providers live à qualifier avec clé."
            ),
        },
        {
            "id": "multimodal.audio",
            "label": "Audio + transcription éditable",
            "status": "harness",
            "detail": (
                "Enregistrement stocké ; ASR stub auto ; transcript éditable. "
                "Whisper/live ASR hors qualification tant que provider non branché."
            ),
            "demo_stub": True,
        },
        {
            "id": "multimodal.tts",
            "label": "Synthèse vocale",
            "status": "harness",
            "detail": "TTS stub via /v1/audio/speech — pas de voix temps réel (lot séparé).",
            "demo_stub": True,
        },
        {
            "id": "multimodal.realtime_voice",
            "label": "Voix temps réel",
            "status": "unavailable",
            "detail": "Hors scope Lot 5 — lot séparé.",
        },
        {
            "id": "multimodal.image_gen",
            "label": "Génération d’images",
            "status": "unavailable",
            "detail": "Hors scope Lot 5 — stubs historiques non présentés comme branchés.",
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
