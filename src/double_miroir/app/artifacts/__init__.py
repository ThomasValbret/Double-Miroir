"""Versioned artifacts / canvas — content lives outside messages."""

from double_miroir.app.artifacts.code_canvas import (
    extract_fenced_blocks,
    preview_payload,
    promote_code_to_artifacts,
)
from double_miroir.app.artifacts.manager import ArtifactManager

__all__ = [
    "ArtifactManager",
    "extract_fenced_blocks",
    "preview_payload",
    "promote_code_to_artifacts",
]
