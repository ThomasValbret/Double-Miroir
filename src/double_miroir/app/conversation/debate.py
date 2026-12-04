"""Optional light multi-model debate (§9) — still one ReAct harness.

Each participant reuses the same ConversationService/gateway path with a
different provider lock; the moderator is a small aux complete() call.
Disabled by default (ChatInferenceConfig.enable_debate).
"""

from __future__ import annotations

from dataclasses import dataclass

from double_miroir.adapters.providers.base import CompletionRequest, Provider
from double_miroir.app.conversation.inference import InferenceParams


@dataclass(frozen=True)
class DebateTurn:
    provider: str
    text: str


@dataclass(frozen=True)
class DebateResult:
    turns: list[DebateTurn]
    synthesis: str


MODERATOR_PROMPT = """Tu es un modérateur. Synthétise le débat suivant en une réponse unique,
en conservant les désaccords substantiels et en écartant les redites.
Température conceptuelle: neutre. Sortie: la synthèse seule.

DEBAT :
{debate}
"""


def moderate_debate(
    moderator: Provider,
    *,
    turns: list[DebateTurn],
    params: InferenceParams | None = None,
    call_port: object | None = None,
    run_id: object | None = None,
) -> DebateResult:
    params = params or InferenceParams(temperature=0.0, max_tokens=800)
    blob = "\n\n".join(f"[{t.provider}]\n{t.text}" for t in turns)
    req = CompletionRequest(
        messages=[
            {"role": "system", "content": "Modérateur de débat multi-modèles."},
            {"role": "user", "content": MODERATOR_PROMPT.format(debate=blob)},
        ],
        temperature=params.temperature,
        max_tokens=params.max_tokens,
    )
    try:
        if call_port is not None:
            result, _ = call_port.complete(  # type: ignore[attr-defined]
                moderator,
                req,
                phase="debate.moderate",
                kind="aux",
                run_id=run_id,
            )
        else:
            result = moderator.complete(req)
        synthesis = (result.text or "").strip()
    except Exception:
        synthesis = turns[-1].text if turns else ""
    return DebateResult(turns=turns, synthesis=synthesis)
