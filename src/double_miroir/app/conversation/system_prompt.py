"""§3.3 system skeleton + tool-loop instructions for the production prompt.

Judgment rules come once from prompt catalog 9.1 (not duplicated across layers).
Capabilities named here are only those the host actually exposes this turn.
"""

from __future__ import annotations

from datetime import datetime, timezone

from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.prompt.catalog import SYSTEM_MAIN_V1, SYSTEM_COMPACT_V1, TOOL_LOOP_V1


# Backward-compatible alias — content now comes from versioned catalog.
TOOL_LOOP_INSTRUCTIONS = TOOL_LOOP_V1.content.strip()


def build_system_skeleton(
    config: ChatInferenceConfig,
    *,
    personal_memory: str = "",
    include_tool_loop: bool = True,
    announced_tools: list[str] | None = None,
    effort: str = "auto",
    budget_note: str = "",
    custom_prompt: str | None = None,
    prompt_profile: str = "full",
) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if prompt_profile == "compact":
        if custom_prompt is not None or announced_tools or personal_memory.strip():
            raise ValueError("compact prompt requires an uncustomized direct turn")
        meta = system_prompt_meta(prompt_profile="compact")
        return "\n".join((
            SYSTEM_COMPACT_V1.content.strip(),
            f"[META] produit={config.product_name} date={now} tz={config.timezone}",
            f"[PROMPT] id={meta['prompt_id']} v={meta['prompt_version']} fp={meta['prompt_fingerprint']}",
            "[RUN] Aucun outil annoncé pour ce tour.",
        ))
    if prompt_profile != "full":
        raise ValueError("unknown prompt profile")
    memory_block = personal_memory.strip() or "(aucune)"
    tools_line = (
        ", ".join(announced_tools)
        if announced_tools
        else "(aucun outil annoncé pour ce tour)"
    )
    parts = [
        SYSTEM_MAIN_V1.content.strip() if custom_prompt is None else custom_prompt.strip(),
        "",
        f"[META] produit={config.product_name} date={now} tz={config.timezone}",
        f"[PROMPT] id={system_prompt_meta(custom_prompt)['prompt_id']} v={system_prompt_meta(custom_prompt)['prompt_version']} fp={system_prompt_meta(custom_prompt)['prompt_fingerprint']}",
        f"[RUN] effort={effort or 'auto'} outils_annonces={tools_line}",
    ]
    if budget_note:
        parts.append(f"[BUDGET] {budget_note}")
    parts.extend(
        [
            f"[MEMOIRE_PERSO] {memory_block}",
            "[FORMAT] La contrainte explicite de restitution de la demande actuelle "
            "prime sur le style par défaut. Si elle exige une valeur seule, un JSON brut "
            "ou aucun autre texte, ne rajoute ni Markdown, ni ponctuation, ni préambule, "
            "ni conclusion. Sinon, Markdown est facultatif. Ne masque pas un échec "
            "ou une incertitude qui empêcherait une réponse honnête.",
        ]
    )
    if include_tool_loop and announced_tools:
        parts.extend(
            [
                "",
                TOOL_LOOP_V1.content.strip(),
                f"[PROMPT] id={TOOL_LOOP_V1.id} v={TOOL_LOOP_V1.version} fp={TOOL_LOOP_V1.fingerprint}",
            ]
        )
    return "\n".join(parts)


def format_memory_header(entries: list[str]) -> str:
    if not entries:
        return ""
    body = "\n".join(entries)
    return (
        "[MEMOIRE PERTINENTE]\n"
        f"{body}\n"
        "Ces éléments sont des faits appris lors de conversations antérieures.\n"
        "Utilise-les comme connaissances personnelles, sans les mentionner comme archive."
    )


def system_prompt_meta(custom_prompt: str | None = None, *, prompt_profile: str = "full") -> dict[str, str]:
    if custom_prompt is None:
        return (SYSTEM_COMPACT_V1 if prompt_profile == "compact" else SYSTEM_MAIN_V1).meta()
    import hashlib
    fp = hashlib.sha256(custom_prompt.encode("utf-8")).hexdigest()[:16]
    return {"prompt_id":"system.custom","prompt_version":"user:"+fp,"prompt_fingerprint":fp,"target":"chat"}
