"""Typed content parts + vision/audio helpers (Lot 5 / étape 12)."""

from double_miroir.app.modalities.evidence import format_audio_evidence, format_ocr_evidence
from double_miroir.app.modalities.parts import (
    ContentPart,
    ModalityPlan,
    normalize_parts,
    plan_modalities,
)
from double_miroir.app.modalities.stage import stage_attachments_on_working

__all__ = [
    "ContentPart",
    "ModalityPlan",
    "format_audio_evidence",
    "format_ocr_evidence",
    "normalize_parts",
    "plan_modalities",
    "stage_attachments_on_working",
]
