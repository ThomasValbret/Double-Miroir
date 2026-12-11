"""Conservative, deterministic selection of the instruction presentation.

No classifier call and no retrieval bypass. A compact turn must be fresh,
direct, tool-free and free of contextual dependencies. Uncertainty selects
the full prompt, not a shorter authority boundary.
"""
from __future__ import annotations


def select_prompt_profile(*, mode, route, text, intent, cognitive,
                          strategy, effort, has_tools, has_context):
    result = {"policy_version": "1", "requested": mode, "selected": "full"}
    if mode != "adaptive":
        return {**result, "reason": "explicit_full_or_legacy"}
    if route != "send":
        return {**result, "reason": "nonstandard_route"}
    if has_context:
        return {**result, "reason": "contextual_dependencies"}
    if has_tools or intent.needs_tools or not intent.conversationnelle:
        return {**result, "reason": "tools_or_nonconversation"}
    if (intent.goal != "answer" or intent.effect != "absent"
            or intent.corpus_mode != "none" or intent.freshness_needed):
        return {**result, "reason": "intent_requires_full"}
    if (strategy != "direct" or cognitive.get("method") != "direct"
            or cognitive.get("aux_requested") or effort not in {"auto", "rapide"}):
        return {**result, "reason": "cognitive_or_agentic_route"}
    if not text.strip() or len(text) > 600:
        return {**result, "reason": "length_or_empty"}
    return {**result, "selected": "compact", "reason": "fresh_direct_without_dependencies"}
