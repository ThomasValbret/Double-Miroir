"""INTAKE helpers: intent classification + query rewrite via the gateway.

Called from ConversationService while advancing the existing ReAct machine
(INTAKE → CONTEXTUALIZE). No separate agent loop.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, Sequence

from double_miroir.adapters.providers.base import CompletionRequest, Provider
from double_miroir.app.conversation.inference import ChatInferenceConfig, InferenceParams
from double_miroir.app.prompt.catalog import CLASSIFY_V1, REWRITE_V1
from double_miroir.app.prompt.structured import parse_structured_json
from double_miroir.app.tools.execution_allowlist import CODE_ANNOUNCED_TOOLS
from double_miroir.domain.entities import Message

# Backward-compatible names for fixtures that still import these strings.
INTENT_PROMPT = CLASSIFY_V1.content
REWRITE_PROMPT = REWRITE_V1.content


@dataclass(frozen=True)
class IntentRoute:
    recherche_web: bool = False
    code: bool = False
    memoire: bool = False
    fichiers: bool = False
    conversationnelle: bool = True
    urgence_outils: str = "aucune"
    goal: str = "answer"
    freshness_needed: bool = False
    corpus_mode: str = "none"
    effect: str = "absent"
    reason: str = ""

    @property
    def needs_tools(self) -> bool:
        return any(
            (self.recherche_web, self.code, self.memoire, self.fichiers)
        ) or self.urgence_outils in {"haute", "moyenne"}

    def tool_names(self) -> list[str]:
        """Auto-run tools for the ReAct SELECT→ACT loop (subset of announced).

        Simple web needs keep ``search.cited`` only. ``research.deep`` is
        auto-run only on explicit documentary / exhaustive signals so every
        « cherche » does not trigger a public crawl.
        """
        names: list[str] = []
        if self.recherche_web:
            if self._wants_deep_research_autorun():
                names.append("research.deep")
            else:
                names.append("search.cited")
        if self.code:
            names.append("code.exec")
        if self.fichiers:
            names.append("files.read")
        if self.memoire:
            names.append("memory.recall")
        return names

    def _wants_deep_research_autorun(self) -> bool:
        if self.corpus_mode == "exhaustive":
            return True
        reason = (self.reason or "").lower()
        return any(
            k in reason
            for k in (
                "deep research",
                "recherche approfondie",
                "enquête",
                "documentaire",
                "web_public",
                "crawl",
            )
        )

    def announced_tool_names(self) -> list[str]:
        """Tools the model may be offered this turn (policy allowlist)."""
        names = list(self.tool_names())
        if self.recherche_web:
            for extra in (
                "research.deep",
                "research.status",
                "research.evidence",
                "evidence.cite",
                "research.cancel",
                "search.cited",
            ):
                if extra not in names:
                    names.append(extra)
        if self.code:
            for extra in CODE_ANNOUNCED_TOOLS:
                if extra not in names:
                    names.append(extra)
        return names

    def to_dict(self) -> dict[str, Any]:
        return {
            "recherche_web": self.recherche_web,
            "code": self.code,
            "memoire": self.memoire,
            "fichiers": self.fichiers,
            "conversationnelle": self.conversationnelle,
            "urgence_outils": self.urgence_outils,
            "goal": self.goal,
            "freshness_needed": self.freshness_needed,
            "corpus_mode": self.corpus_mode,
            "effect": self.effect,
            "reason": self.reason,
        }


def _history_blob(history: Sequence[Message], *, limit: int = 6) -> str:
    lines: list[str] = []
    for msg in list(history)[-limit:]:
        lines.append(f"{msg.role.value}: {msg.content}")
    return "\n".join(lines) if lines else "(vide)"


def _extract_json(text: str) -> dict:
    parsed = parse_structured_json(text, kind="object")
    return parsed.data if parsed.ok else {}


def _negation_markers(message: str) -> bool:
    lower = message.lower()
    return any(
        k in lower
        for k in (
            "sans le lancer",
            "sans l'exécuter",
            "sans executer",
            "sans exécuter",
            "without running",
            "do not run",
            "ne lance pas",
            "n'exécute pas",
        )
    )


def _web_negated(message: str) -> bool:
    lower = message.lower().replace("’", "'")
    return any(k in lower for k in (
        "ne cherche pas", "ne recherche pas", "sans recherche", "sans chercher",
        "sans le web", "sans internet", "do not search", "don't search", "no web",
        "without searching", "without browsing", "do not browse",
    ))


def documentary_requested(message: str) -> bool:
    lower=message.casefold()
    return any(k in lower for k in ("tout le corpus","tous les documents","toutes les pièces",
        "chaque document","ensemble du corpus","corpus exhaustif","all documents","entire corpus","every document"))


def _sanitize_intent_from_message(message: str, intent: IntentRoute) -> IntentRoute:
    """Host-side bound: explicit negative instructions override model JSON."""
    from double_miroir.app.memory.retrieval import history_requested
    if history_requested(message):
        intent = replace(intent, memoire=True, conversationnelle=False)
        if not any(k in message.lower() for k in ("web", "internet", "actualité", "news", "recherche approfondie")):
            intent = replace(intent, recherche_web=False, freshness_needed=False)
    if documentary_requested(message):
        intent=replace(intent,corpus_mode="exhaustive",fichiers=True,conversationnelle=False)
        if not any(k in message.casefold() for k in ("web","internet","en ligne","online","public search")):
            intent=replace(intent,recherche_web=False,freshness_needed=False)
    if _web_negated(message):
        intent = replace(intent, recherche_web=False, freshness_needed=False,
                         urgence_outils="haute" if (intent.code or intent.memoire or intent.fichiers) else "aucune",
                         conversationnelle=not (intent.code or intent.memoire or intent.fichiers))
    if not _negation_markers(message):
        return intent
    return IntentRoute(
        recherche_web=intent.recherche_web,
        code=False,
        memoire=intent.memoire,
        fichiers=intent.fichiers,
        conversationnelle=not (intent.recherche_web or intent.memoire or intent.fichiers),
        urgence_outils=(
            "aucune"
            if not (intent.recherche_web or intent.memoire or intent.fichiers)
            else intent.urgence_outils
        ),
        goal="answer",
        freshness_needed=intent.freshness_needed,
        corpus_mode=intent.corpus_mode,
        effect="negated",
        reason=intent.reason or "negated_execution",
    )


def _heuristic_intent(message: str) -> IntentRoute:
    from double_miroir.app.memory.retrieval import history_requested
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
    web = web or any(k in lower for k in (
        "derniers changements", "dernières nouvelles", "à jour", "aujourd'hui",
        "latest", "current regulations", "as of today",
    ))
    if _web_negated(message):
        web = False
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
    # Explanation without execution must not set code/execute effect.
    negated_exec = _negation_markers(message)
    explain_only = negated_exec or any(k in lower for k in ("explique", "explain"))
    explicit_exec = (not negated_exec) and any(
        k in lower for k in ("exécute", "execute", "lance le", "run the", "run ")
    )
    # Drafting code is not consent to execute it. Natural-language calculation
    # and explicitly requested workspace edits may offer tools, not preexecute prose.
    compute = any(k in lower for k in ("calcule", "calculer", "calculate", "compute"))
    workspace_action = "workspace" in lower and any(k in lower for k in (
        "écris", "écrit", "modifie", "crée", "write", "modify", "create", "list", "liste",
    ))
    code = bool(code and (explicit_exec or compute or workspace_action))
    if explain_only and not explicit_exec:
        code = False
    mem = any(k in lower for k in ("souviens", "mémoire", "memory", "rappelle")) or history_requested(message)
    # A request to find our previous discussion is local, not a Web search.
    if history_requested(message) and not any(k in lower for k in (
            "web", "internet", "actualité", "news", "recherche approfondie")):
        web = False
    files = any(k in lower for k in ("fichier", "file", "pdf", "document", "pièce jointe", "pièces jointes", "corpus"))
    tools = web or code or mem or files
    goal = "answer"
    effect = "absent"
    if code:
        goal = "execute"
        effect = "explicit"
    elif files or web:
        goal = "read"
        effect = "explicit" if web or files else "absent"
    elif mem:
        goal = "write" if any(k in lower for k in ("souviens", "retiens", "mémorise")) else "answer"
        effect = "explicit" if goal == "write" else "absent"
    if explain_only and not explicit_exec:
        goal = "answer"
        code = False
        tools = web or code or mem or files
        effect = "negated" if ("sans" in lower or "without" in lower or "ne lance" in lower) else "absent"
    deep_markers = (
        "recherche approfondie",
        "deep research",
        "enquête",
        "documentaire",
        "web_public",
        "crawl",
    )
    deep_hit = next((k for k in deep_markers if k in lower), "")
    corpus_mode = "none"
    if any(k in lower for k in ("tout le corpus","tous les documents","toutes les pièces",
                                "chaque document","ensemble du corpus","corpus exhaustif",
                                "all documents","entire corpus","every document")):
        corpus_mode = "exhaustive"
        files=True
        tools=True
    elif files:
        corpus_mode = "targeted"
    elif deep_hit:
        # Natural / button deep: autorun research.deep via reason + exhaustive.
        corpus_mode = "exhaustive"
    return IntentRoute(
        recherche_web=web,
        code=code,
        memoire=mem,
        fichiers=files,
        conversationnelle=not tools,
        urgence_outils="haute" if tools else "aucune",
        goal=goal,
        freshness_needed=web,
        corpus_mode=corpus_mode,
        effect=effect,
        reason=deep_hit or ("exhaustive" if corpus_mode == "exhaustive" else ""),
    )


def classify_intent(
    provider: Provider,
    *,
    message: str,
    history: Sequence[Message],
    params: InferenceParams,
    call_port: Any | None = None,
    run_id: Any | None = None,
) -> IntentRoute:
    prompt = CLASSIFY_V1.render(history=_history_blob(history), message=message)
    try:
        req = CompletionRequest(
            messages=[
                {"role": "system", "content": "Tu es un routeur d'intention JSON."},
                {"role": "user", "content": prompt},
            ],
            temperature=params.temperature,
            max_tokens=params.max_tokens,
            response_format={"type": "json_object"},
        )
        if call_port is not None:
            result, _rec = call_port.complete(
                provider,
                req,
                phase="classify",
                kind="aux",
                run_id=run_id,
                prompt_meta=CLASSIFY_V1.meta(),
            )
        else:
            result = provider.complete(req)
        parsed = parse_structured_json(result.text, kind="object")
        if not parsed.ok:
            # Invalid JSON → bounded heuristic fallback; no tool/memory write.
            fallback = _heuristic_intent(message)
            data = fallback.to_dict()
            data["reason"] = f"invalid_json_fallback:{parsed.reason}"
            return IntentRoute(**data)
        data = parsed.data
        urgence = str(data.get("urgence_outils") or "aucune")
        if urgence not in {"haute", "moyenne", "aucune"}:
            urgence = "aucune"
        goal = str(data.get("goal") or "answer")
        if goal not in {"answer", "read", "compute", "execute", "write"}:
            goal = "answer"
        corpus_mode = str(data.get("corpus_mode") or "none")
        if corpus_mode not in {"none", "targeted", "exhaustive"}:
            corpus_mode = "none"
        effect = str(data.get("effect") or "absent")
        if effect not in {"explicit", "negated", "ambiguous", "absent"}:
            effect = "absent"
        intent = IntentRoute(
            recherche_web=bool(data.get("recherche_web")),
            code=bool(data.get("code")),
            memoire=bool(data.get("memoire")),
            fichiers=bool(data.get("fichiers")),
            conversationnelle=bool(data.get("conversationnelle", True)),
            urgence_outils=urgence,
            goal=goal,
            freshness_needed=bool(data.get("freshness_needed")),
            corpus_mode=corpus_mode,
            effect=effect,
            reason=str(data.get("reason") or "")[:240],
        )
        return _sanitize_intent_from_message(message, intent)
    except Exception:
        return _heuristic_intent(message)


_DISAMBIG_CUES = re.compile(
    r"(?ix)\b("
    r"ça|cela|celui[- ]là|celle[- ]là|ceux[- ]là|celles[- ]là|"
    r"le\s+même|la\s+même|idem|pareil|ci[- ]dessus|above|that|those|"
    r"it|them|this\s+one|the\s+previous|le\s+précédent|la\s+précédente|"
    r"comme\s+avant|same\s+as|y\s+faire|en\s+parle"
    r")\b"
)


def needs_disambiguation(message: str, history: Sequence[Message]) -> bool:
    """Rewrite aux only when the turn is short/referential against prior context."""
    if not history:
        return False
    text = (message or "").strip()
    if not text:
        return False
    tokens = re.findall(r"[A-Za-zÀ-ÿ0-9_]+", text)
    if len(tokens) <= 6 and _DISAMBIG_CUES.search(text):
        return True
    if len(tokens) <= 3 and len(history) >= 1:
        return True
    return bool(_DISAMBIG_CUES.search(text) and len(tokens) <= 12)


def rewrite_query(
    provider: Provider,
    *,
    message: str,
    history: Sequence[Message],
    params: InferenceParams,
    enabled: bool = True,
    call_port: Any | None = None,
    run_id: Any | None = None,
) -> str:
    if not enabled or not history:
        return message
    if not needs_disambiguation(message, history):
        return message
    prompt = REWRITE_V1.render(history=_history_blob(history), message=message)
    try:
        req = CompletionRequest(
            messages=[
                {"role": "system", "content": "Tu réécris des requêtes, rien d'autre."},
                {"role": "user", "content": prompt},
            ],
            temperature=params.temperature,
            max_tokens=params.max_tokens,
        )
        if call_port is not None:
            result, _rec = call_port.complete(
                provider,
                req,
                phase="rewrite",
                kind="aux",
                run_id=run_id,
                prompt_meta=REWRITE_V1.meta(),
            )
        else:
            result = provider.complete(req)
        text = (result.text or "").strip()
        parsed = parse_structured_json(text, kind="object")
        if parsed.ok and isinstance(parsed.data, dict) and parsed.data.get("query"):
            return str(parsed.data["query"]).strip() or message
        # Invalid / non-object JSON → keep original message (no invented rewrite).
        if not parsed.ok:
            return message
        # Plain-text fallback when model ignores JSON object shape.
        return text.splitlines()[0].strip() if text else message
    except Exception:
        return message


def run_intake(
    provider: Provider | None,
    *,
    message: str,
    history: Sequence[Message],
    config: ChatInferenceConfig,
    call_port: Any | None = None,
    run_id: Any | None = None,
) -> tuple[IntentRoute, str]:
    """Classify + optional rewrite. Without aux, heuristics keep the original text."""
    if provider is None or not config.enable_intake_aux:
        return _sanitize_intent_from_message(message,_heuristic_intent(message)), message
    intent = classify_intent(
        provider,
        message=message,
        history=history,
        params=config.classification,
        call_port=call_port,
        run_id=run_id,
    )
    want_rewrite = bool(config.enable_rewrite) and needs_disambiguation(
        message, history
    )
    rewritten = rewrite_query(
        provider,
        message=message,
        history=history,
        params=config.rewrite,
        enabled=want_rewrite,
        call_port=call_port,
        run_id=run_id,
    )
    return intent, rewritten
