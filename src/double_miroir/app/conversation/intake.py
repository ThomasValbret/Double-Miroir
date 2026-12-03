"""INTAKE helpers: intent classification + query rewrite via the gateway.

Called from ConversationService while advancing the existing ReAct machine
(INTAKE → CONTEXTUALIZE). No separate agent loop.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Sequence

from double_miroir.adapters.providers.base import CompletionRequest, Provider
from double_miroir.app.conversation.inference import ChatInferenceConfig, InferenceParams
from double_miroir.app.tools.execution_allowlist import CODE_ANNOUNCED_TOOLS
from double_miroir.domain.entities import Message


INTENT_PROMPT = """Classifie la demande suivante. Sortie JSON stricte :
{{"recherche_web": bool, "code": bool, "memoire": bool, "fichiers": bool,
"conversationnelle": bool, "urgence_outils": "haute|moyenne|aucune"}}.
Répond true uniquement si la demande est irrésoluble sans l'outil.
Si plusieurs outils, indique-les tous.

HISTORIQUE_RECENT : {history}
DEMANDE : {message}
"""

REWRITE_PROMPT = """Réécris la dernière demande de l'utilisateur en une requête autonome,
compréhensible sans l'historique. Conserve la langue de l'utilisateur,
ses termes exacts, ses contraintes numériques et temporelles.
Ne réponds pas à la demande. Ne fais aucun commentaire. Sortie : la requête seule.

CONVERSATION : {history}
DEMANDE : {message}
REQUETE_REECRITE :
"""


@dataclass(frozen=True)
class IntentRoute:
    recherche_web: bool = False
    code: bool = False
    memoire: bool = False
    fichiers: bool = False
    conversationnelle: bool = True
    urgence_outils: str = "aucune"

    @property
    def needs_tools(self) -> bool:
        return any(
            (self.recherche_web, self.code, self.memoire, self.fichiers)
        ) or self.urgence_outils in {"haute", "moyenne"}

    def tool_names(self) -> list[str]:
        """Auto-run tools for the ReAct SELECT→ACT loop (subset of announced)."""
        names: list[str] = []
        if self.recherche_web:
            # Deep research (public web, no paid API) + light cited corpus search.
            names.append("research.deep")
            names.append("search.cited")
        if self.code:
            names.append("code.exec")
        if self.fichiers:
            names.append("files.read")
        if self.memoire:
            names.append("memory.recall")
        return names

    def announced_tool_names(self) -> list[str]:
        """Tools the model may be offered this turn (policy allowlist).

        Code turns also announce workspace / host.command / isolation so the
        model can drive CSV→archive without enabling undeclared tools.
        """
        names = list(self.tool_names())
        if self.code:
            for extra in CODE_ANNOUNCED_TOOLS:
                if extra not in names:
                    names.append(extra)
        return names


def _history_blob(history: Sequence[Message], *, limit: int = 6) -> str:
    lines: list[str] = []
    for msg in list(history)[-limit:]:
        lines.append(f"{msg.role.value}: {msg.content}")
    return "\n".join(lines) if lines else "(vide)"


def _extract_json(text: str) -> dict:
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                return {}
        return {}


def _heuristic_intent(message: str) -> IntentRoute:
    lower = message.lower()
    web = any(
        k in lower
        for k in (
            "cherche",
            "search",
            "web",
            "actualité",
            "news",
            "recherche approfondie",
            "deep research",
            "enquête",
            "sources",
            "cite",
            "citations",
        )
    )
    code = any(
        k in lower
        for k in (
            "code",
            "python",
            "exécute",
            "execute",
            "script",
            "calcul",
            "csv",
            "sandbox",
            "workspace",
        )
    )
    mem = any(k in lower for k in ("souviens", "mémoire", "memory", "rappelle"))
    files = any(k in lower for k in ("fichier", "file", "pdf", "document"))
    tools = web or code or mem or files
    return IntentRoute(
        recherche_web=web,
        code=code,
        memoire=mem,
        fichiers=files,
        conversationnelle=not tools,
        urgence_outils="haute" if tools else "aucune",
    )


def classify_intent(
    provider: Provider,
    *,
    message: str,
    history: Sequence[Message],
    params: InferenceParams,
) -> IntentRoute:
    prompt = INTENT_PROMPT.format(history=_history_blob(history), message=message)
    try:
        result = provider.complete(
            CompletionRequest(
                messages=[
                    {"role": "system", "content": "Tu es un routeur d'intention JSON."},
                    {"role": "user", "content": prompt},
                ],
                temperature=params.temperature,
                max_tokens=params.max_tokens,
                response_format={"type": "json_object"},
            )
        )
        data = _extract_json(result.text)
        if not data:
            return _heuristic_intent(message)
        urgence = str(data.get("urgence_outils") or "aucune")
        if urgence not in {"haute", "moyenne", "aucune"}:
            urgence = "aucune"
        return IntentRoute(
            recherche_web=bool(data.get("recherche_web")),
            code=bool(data.get("code")),
            memoire=bool(data.get("memoire")),
            fichiers=bool(data.get("fichiers")),
            conversationnelle=bool(data.get("conversationnelle", True)),
            urgence_outils=urgence,
        )
    except Exception:
        return _heuristic_intent(message)


def rewrite_query(
    provider: Provider,
    *,
    message: str,
    history: Sequence[Message],
    params: InferenceParams,
    enabled: bool = True,
) -> str:
    if not enabled or not history:
        return message
    prompt = REWRITE_PROMPT.format(history=_history_blob(history), message=message)
    try:
        result = provider.complete(
            CompletionRequest(
                messages=[
                    {"role": "system", "content": "Tu réécris des requêtes, rien d'autre."},
                    {"role": "user", "content": prompt},
                ],
                temperature=params.temperature,
                max_tokens=params.max_tokens,
            )
        )
        text = (result.text or "").strip()
        return text or message
    except Exception:
        return message


def run_intake(
    provider: Provider | None,
    *,
    message: str,
    history: Sequence[Message],
    config: ChatInferenceConfig,
) -> tuple[IntentRoute, str]:
    """Classify + optional rewrite. Without aux, heuristics keep the original text."""
    if provider is None or not config.enable_intake_aux:
        return _heuristic_intent(message), message
    intent = classify_intent(
        provider, message=message, history=history, params=config.classification
    )
    rewritten = rewrite_query(
        provider,
        message=message,
        history=history,
        params=config.rewrite,
        enabled=config.enable_rewrite,
    )
    return intent, rewritten
