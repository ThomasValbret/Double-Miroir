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

CapabilityStatus = Literal[
    "qualified", "harness", "experimental", "unavailable", "preview"
]


def _env(*names: str) -> bool:
    return any(bool((os.environ.get(n) or "").strip()) for n in names)


def _asr_capability() -> dict[str, Any]:
    from double_miroir.app.multimodal.asr import asr_status

    info = asr_status()
    status = str(info.get("status") or "preview")
    # Map engine statuses onto the product capability vocabulary.
    # asr_status may already return harness/qualified/preview/unavailable/live.
    if status in {"live", "harness", "qualified"}:
        mapped: CapabilityStatus = "harness" if status != "qualified" else "qualified"
    elif status == "unavailable":
        mapped = "unavailable"
    else:
        mapped = "preview"
    return {
        "status": mapped,
        "detail": str(info.get("detail") or ""),
        "demo_stub": bool(info.get("demo_stub")),
        "provider": info.get("provider"),
        "model": info.get("model"),
        "engine_status": status,
    }


def _code_exec_capability() -> dict[str, Any]:
    from double_miroir.sandboxd.isolation import generated_code_execution_status

    gen = generated_code_execution_status()
    if gen.get("status") == "available":
        return {
            "id": "code.exec",
            "label": "Exécution code isolée",
            "status": "qualified",
            "detail": (
                "Backend OS (microVM) prouvé — code.exec disponible ; "
                "workspace R/W ; host.command allowlist."
            ),
            "generated_code": gen,
        }
    return {
        "id": "code.exec",
        "label": "Exécution code isolée",
        "status": "unavailable",
        "detail": str(
            gen.get("detail")
            or "Backend OS non prouvé — exécution générée indisponible."
        ),
        "demo_stub": True,
        "demo_limited": True,
        "generated_code": gen,
    }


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
    asr_cap = _asr_capability()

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
        _code_exec_capability(),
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
                        "Allowlist chat : research.deep / .status / .evidence. "
                        "Auto-run simple = search.cited ; deep annoncé "
                        "(autorun si exhaustive / reason documentaire). "
                        "Backend public : DDG/Wiki/fetch/crawl. "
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
            "id": "connectors.local_folder",
            "label": "Dossier local (sync borné)",
            "status": "harness",
            "detail": (
                "Racines autorisées, lecture seule serveur ; sync_bounded avec "
                "identité/révision/curseur ; révocation → purge index préfixe. "
                "Bindings process-local (pas de store PG dédié)."
            ),
        },
        {
            "id": "connectors.project_url",
            "label": "URL projet versionnée",
            "status": "harness",
            "detail": (
                "Captures versionnées (digest, provenance) → corpus ; "
                "anciennes versions conservées (pas d’écrasement silencieux)."
            ),
        },
        {
            "id": "connectors.notion",
            "label": "Notion (fixtures / live)",
            "status": "experimental" if not _env("NOTION_API_KEY") else "harness",
            "detail": (
                "Fixtures protocole + pagination/reprise/révocation. "
                + (
                    "NOTION_API_KEY présente — live qualifiable."
                    if _env("NOTION_API_KEY")
                    else "Sans clé : fixtures ; live_qualification ouverte."
                )
            ),
            "demo_stub": not _env("NOTION_API_KEY"),
        },
        {
            "id": "corpus.phases",
            "label": "Phases corpus (select/batch/synth/verify)",
            "status": "harness",
            "detail": (
                "CorpusPhaseRunner sous budget ; templates catalogue branchés "
                "comme phases métriquées (hôte peut éviter 4 appels LLM)."
            ),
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
                "Parts image typées (SPA + /v1/turns) → vision native si pack.vision ; "
                "sinon OCR/texte. Mock-alpha pixels ; Anthropic convertit image_url→image ; "
                + (
                    "clés OpenAI/Gemini présentes — vision live qualifiable."
                    if (openai or gemini)
                    else "providers live à qualifier avec clé."
                )
            ),
        },
        {
            "id": "multimodal.audio",
            "label": "Audio + transcription éditable",
            "status": asr_cap["status"],
            "detail": asr_cap["detail"],
            "demo_stub": bool(asr_cap.get("demo_stub")),
            "asr": asr_cap,
        },
        {
            "id": "multimodal.tts",
            "label": "Synthèse vocale",
            "status": "preview",
            "detail": (
                "TTS via /v1/audio/speech en prévisualisation/stub — "
                "pas de voix temps réel (lot séparé). Statut explicite, pas « live »."
            ),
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
            "detail": "Handles opaques + sync stub ; pas d’OAuth live (calendar/mail).",
            "demo_stub": True,
        },
        {
            "id": "persistence.postgres",
            "label": "Persistance PostgreSQL",
            "status": "qualified" if _env("DATABASE_URL") else "harness",
            "detail": (
                "compose_service → stores PG (sources, corpus, chat, connexions) ; "
                "migrations 001–017 ; sans DSN : persistence.mode=volatile explicite."
                if _env("DATABASE_URL")
                else "Sans DATABASE_URL : mode volatil explicite (tests/CI unit)."
            ),
        },
    ]


def capabilities_snapshot() -> dict[str, Any]:
    rows = capability_catalog()
    counts: dict[str, int] = {
        "qualified": 0,
        "harness": 0,
        "experimental": 0,
        "unavailable": 0,
        "preview": 0,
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
            "preview": "Stub / prévisualisation — ne pas présenter comme résultat réel",
        },
    }
