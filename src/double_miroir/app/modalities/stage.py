"""Shared modality staging for SPA chat and /v1/turns."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from double_miroir.app.modalities.parts import normalize_parts, plan_modalities


def stage_attachments_on_working(
    *,
    working: dict[str, Any],
    attachments: Any,
    actor: UUID,
    content: str,
    attachment_ids: list[UUID] | None,
    vision_capable: bool,
) -> dict[str, Any]:
    """Plan typed modalities and stash vision/audio on working memory.

    Returns the modality plan dict (also stored under working['modality_plan']).
    """
    if not attachment_ids:
        return working.get("modality_plan") or {}
    typed = normalize_parts(content=content, attachment_ids=list(attachment_ids))
    plan = plan_modalities(
        typed,
        attachments=attachments,
        actor=actor,
        vision_capable=vision_capable,
    )
    working["modality_plan"] = plan.to_dict()
    working["vision_mode"] = plan.vision_mode
    working["audio_mode"] = plan.audio_mode
    working["vision_parts"] = [
        p.to_dict() | {"data_b64": p.data_b64, "mime_type": p.mime_type}
        for p in plan.parts
        if p.type == "image" and plan.vision_mode == "native"
    ]
    working["attachment_ids"] = [str(a) for a in plan.attachment_ids]
    return plan.to_dict()
