"""Configurable inference profiles for the single chat harness (§8).

These parameters tune calls that already go through the provider gateway /
ReAct run path — they are not a second orchestrator.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class InferenceParams:
    temperature: float = 0.0
    max_tokens: int = 256
    provider: str | None = None  # None → gateway.resolve_aux / run lock


@dataclass(frozen=True)
class ChatInferenceConfig:
    """Profiles from frontier-chat-pipeline §8, applied inside ConversationService."""

    product_name: str = "Double-Miroir"
    editor_name: str = "Double-Miroir"
    timezone: str = "Europe/Paris"

    classification: InferenceParams = field(
        default_factory=lambda: InferenceParams(temperature=0.0, max_tokens=200)
    )
    rewrite: InferenceParams = field(
        default_factory=lambda: InferenceParams(temperature=0.2, max_tokens=256)
    )
    compaction: InferenceParams = field(
        default_factory=lambda: InferenceParams(temperature=0.2, max_tokens=1200)
    )
    # Lot 1: Auto ceiling (32768+) — resolved against the provider window at
    # send time; no more hardcoded 4096 / context//4.
    main: InferenceParams = field(
        default_factory=lambda: InferenceParams(temperature=0.7, max_tokens=32_768)
    )
    generation_ceiling: str = "auto"  # profile-level default ("auto" or int)
    memory_extract: InferenceParams = field(
        default_factory=lambda: InferenceParams(temperature=0.0, max_tokens=500)
    )
    memory_update: InferenceParams = field(
        default_factory=lambda: InferenceParams(temperature=0.2, max_tokens=400)
    )
    title_suggestions: InferenceParams = field(
        default_factory=lambda: InferenceParams(temperature=0.85, max_tokens=300)
    )

    max_tool_iterations: int = 8
    max_aux_calls: int = 16
    recent_turns_keep: int = 6
    compaction_trigger_turns: int = 12
    # Minimum uncovered suffix size before a delta compaction aux is worth it.
    compaction_min_delta: int = 3
    suggestion_count: int = 3

    # Lot 3 / étape 8 defaults: simple turn = one critical-path model call.
    # Aux rewrite/classify only when explicitly enabled; title is local;
    # suggestions off unless requested; extraction conditional after commit.
    enable_rewrite: bool = False
    enable_compaction: bool = True  # uses cached summary on critical path
    enable_async_memory: bool = True
    enable_async_postprocess: bool = False  # legacy umbrella; prefer enable_suggestions
    enable_suggestions: bool = False  # on-demand only (étape 8)
    enable_debate: bool = False
    # Adaptive only changes the instruction presentation, never data authority.
    # "full" retains the previous prompt for controlled comparisons.
    context_prompt_mode: str = "adaptive"
    # Additional plan/review passes only on explicit deliberation or deep complex turns.
    enable_cognitive_aux: bool = True
    enable_native_delegation: bool = True
    enable_research_planner: bool = True
    # When False, INTAKE uses heuristics only — no aux complete() calls.
    enable_intake_aux: bool = False
    # When True, compaction LLM runs after commit (delta), not before synthesize.
    compaction_after_commit: bool = True
    local_title: bool = True
    aux_provider: str | None = None


def _env_flag(name: str, default: bool = False) -> bool:
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def config_from_env() -> ChatInferenceConfig:
    """Override a few knobs from env without inventing a second harness."""
    base = ChatInferenceConfig()
    product = (os.environ.get("DM_PRODUCT_NAME") or base.product_name).strip()
    editor = (os.environ.get("DM_EDITOR_NAME") or base.editor_name).strip()
    tz = (os.environ.get("DM_TZ") or base.timezone).strip()
    aux = (os.environ.get("DM_AUX_PROVIDER") or "").strip() or None
    max_iter = int(os.environ.get("DM_MAX_TOOL_ITERATIONS") or base.max_tool_iterations)
    simple = _env_flag("DM_SIMPLE_CHAT", False)
    enable_rewrite = False if simple else _env_flag("DM_ENABLE_REWRITE", base.enable_rewrite)
    enable_intake_aux = False if simple else _env_flag(
        "DM_ENABLE_INTAKE_AUX", base.enable_intake_aux
    )
    enable_compaction = False if simple else _env_flag(
        "DM_ENABLE_COMPACTION", base.enable_compaction
    )
    enable_async_memory = False if simple else _env_flag(
        "DM_ENABLE_ASYNC_MEMORY", base.enable_async_memory
    )
    enable_async_postprocess = False if simple else _env_flag(
        "DM_ENABLE_ASYNC_POSTPROCESS", base.enable_async_postprocess
    )
    enable_suggestions = False if simple else _env_flag(
        "DM_ENABLE_SUGGESTIONS",
        base.enable_suggestions or enable_async_postprocess,
    )
    context_prompt_mode = (os.environ.get("DM_CONTEXT_PROMPT_MODE") or base.context_prompt_mode).strip().lower()
    if context_prompt_mode not in {"adaptive", "full"}:
        raise ValueError("DM_CONTEXT_PROMPT_MODE must be adaptive or full")
    return ChatInferenceConfig(
        product_name=product,
        context_prompt_mode=context_prompt_mode,
        editor_name=editor,
        timezone=tz,
        classification=base.classification,
        rewrite=base.rewrite,
        compaction=base.compaction,
        main=base.main,
        memory_extract=base.memory_extract,
        memory_update=base.memory_update,
        title_suggestions=base.title_suggestions,
        max_tool_iterations=max_iter,
        max_aux_calls=max(0, min(128, int(os.environ.get("DM_MAX_AUX_CALLS") or base.max_aux_calls))),
        recent_turns_keep=base.recent_turns_keep,
        compaction_trigger_turns=base.compaction_trigger_turns,
        compaction_min_delta=int(
            os.environ.get("DM_COMPACTION_MIN_DELTA") or base.compaction_min_delta
        ),
        suggestion_count=base.suggestion_count,
        enable_rewrite=enable_rewrite,
        enable_compaction=enable_compaction,
        enable_async_memory=enable_async_memory,
        enable_async_postprocess=enable_async_postprocess,
        enable_suggestions=enable_suggestions,
        enable_debate=_env_flag("DM_ENABLE_DEBATE", False),
        enable_cognitive_aux=False if simple else _env_flag(
            "DM_ENABLE_COGNITIVE_AUX", base.enable_cognitive_aux),
        enable_native_delegation=False if simple else _env_flag("DM_ENABLE_NATIVE_DELEGATION", base.enable_native_delegation),
        enable_research_planner=False if simple else _env_flag(
            "DM_ENABLE_RESEARCH_PLANNER", base.enable_research_planner),
        enable_intake_aux=enable_intake_aux,
        compaction_after_commit=_env_flag(
            "DM_COMPACTION_AFTER_COMMIT", base.compaction_after_commit
        ),
        local_title=_env_flag("DM_LOCAL_TITLE", base.local_title),
        aux_provider=aux,
    )
