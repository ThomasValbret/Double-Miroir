"""Intent / label classifiers with explicit provider field (gateway-routed)."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

from double_miroir.adapters.providers.base import CompletionRequest
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.app.conversation.intake import INTENT_PROMPT, IntentRoute


@dataclass(frozen=True)
class ClassifierResult:
    provider: str
    model: str
    labels: dict[str, Any]
    raw_text: str
    stub: bool = False


class ClassifierService:
    """Classify user intents (and arbitrary label sets) via a named provider."""

    def __init__(
        self,
        gateway: ProviderGateway | None = None,
        *,
        default_provider: str | None = None,
    ) -> None:
        self.gateway = gateway or ProviderGateway()
        self.default_provider = (
            default_provider
            or os.environ.get("DM_CLASSIFIER_PROVIDER")
            or os.environ.get("DM_AUX_PROVIDER")
            or None
        )

    def classify_intent(
        self,
        message: str,
        *,
        history: str = "",
        provider: str | None = None,
    ) -> ClassifierResult:
        name = provider or self.default_provider
        aux = self.gateway.resolve_aux(name)
        pack = aux.pack
        prompt = INTENT_PROMPT.format(history=history or "(vide)", message=message)
        try:
            result = aux.complete(
                CompletionRequest(
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.0,
                    max_tokens=256,
                    response_format={"type": "json_object"},
                )
            )
            labels = self._parse_intent(result.text)
            stub = pack.provider.startswith("mock")
            return ClassifierResult(
                provider=pack.provider,
                model=pack.model,
                labels=labels,
                raw_text=result.text,
                stub=stub,
            )
        except Exception as exc:  # noqa: BLE001 — fall back deterministically
            labels = self._heuristic(message)
            labels["_error"] = type(exc).__name__
            return ClassifierResult(
                provider=pack.provider,
                model=pack.model,
                labels=labels,
                raw_text="",
                stub=True,
            )

    def classify_labels(
        self,
        text: str,
        *,
        schema_hint: str,
        provider: str | None = None,
    ) -> ClassifierResult:
        name = provider or self.default_provider
        aux = self.gateway.resolve_aux(name)
        pack = aux.pack
        prompt = (
            f"Classifie le texte. Sortie JSON stricte conforme à: {schema_hint}\n"
            f"TEXTE: {text}"
        )
        try:
            result = aux.complete(
                CompletionRequest(
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.0,
                    max_tokens=256,
                )
            )
            labels = self._extract_json(result.text)
            return ClassifierResult(
                provider=pack.provider,
                model=pack.model,
                labels=labels,
                raw_text=result.text,
                stub=pack.provider.startswith("mock"),
            )
        except Exception as exc:  # noqa: BLE001
            return ClassifierResult(
                provider=pack.provider,
                model=pack.model,
                labels={"error": type(exc).__name__},
                raw_text="",
                stub=True,
            )

    def to_intent_route(self, result: ClassifierResult) -> IntentRoute:
        d = result.labels
        return IntentRoute(
            recherche_web=bool(d.get("recherche_web")),
            code=bool(d.get("code")),
            memoire=bool(d.get("memoire")),
            fichiers=bool(d.get("fichiers")),
            conversationnelle=bool(d.get("conversationnelle", True)),
            urgence_outils=str(d.get("urgence_outils") or "aucune"),
        )

    @staticmethod
    def _parse_intent(text: str) -> dict[str, Any]:
        data = ClassifierService._extract_json(text)
        return {
            "recherche_web": bool(data.get("recherche_web")),
            "code": bool(data.get("code")),
            "memoire": bool(data.get("memoire")),
            "fichiers": bool(data.get("fichiers")),
            "conversationnelle": bool(data.get("conversationnelle", True)),
            "urgence_outils": str(data.get("urgence_outils") or "aucune"),
        }

    @staticmethod
    def _extract_json(text: str) -> dict[str, Any]:
        text = (text or "").strip()
        try:
            data = json.loads(text)
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", text, flags=re.DOTALL)
            if not match:
                return {}
            try:
                data = json.loads(match.group(0))
                return data if isinstance(data, dict) else {}
            except json.JSONDecodeError:
                return {}

    @staticmethod
    def _heuristic(message: str) -> dict[str, Any]:
        lower = message.lower()
        return {
            "recherche_web": any(k in lower for k in ("search", "web", "cherche", "google")),
            "code": any(k in lower for k in ("code", "python", "script", "bug")),
            "memoire": any(k in lower for k in ("souviens", "mémoire", "memory", "rappel")),
            "fichiers": any(k in lower for k in ("fichier", "file", "pdf", "zip", "ocr")),
            "conversationnelle": True,
            "urgence_outils": "moyenne"
            if any(k in lower for k in ("fichier", "file", "code", "search"))
            else "aucune",
        }
