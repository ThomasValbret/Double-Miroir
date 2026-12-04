"""Optional light multi-model debate (§9) — still one ReAct harness.

Each participant reuses the same ConversationService/gateway path with a
different provider lock; the moderator is a small aux complete() call.
Disabled by default (ChatInferenceConfig.enable_debate).
"""

from __future__ import annotations

from dataclasses import dataclass

from double_miroir.adapters.providers.base import CompletionRequest, Provider
from double_miroir.app.conversation.inference import InferenceParams
from double_miroir.app.prompt.catalog import DEBATE_V1


@dataclass(frozen=True)
class DebateTurn:
    provider: str
    text: str


@dataclass(frozen=True)
class DebateResult:
    turns: list[DebateTurn]
    synthesis: str
    prompt_meta: dict[str, str] | None = None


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
    prompt = DEBATE_V1.render() + f"\nDEBAT :\n{blob}\n"
    meta = DEBATE_V1.meta()
    req = CompletionRequest(
        messages=[
            {"role": "system", "content": "Modérateur de débat multi-modèles."},
            {"role": "user", "content": prompt},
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
                prompt_meta=meta,
            )
        else:
            result = moderator.complete(req)
        synthesis = (result.text or "").strip()
    except Exception:
        synthesis = turns[-1].text if turns else ""
    return DebateResult(turns=turns, synthesis=synthesis, prompt_meta=meta)
