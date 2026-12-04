"""Prompt compilation and versioned instruction layers."""

from double_miroir.app.prompt.catalog import (
    CATALOG,
    PHASE_MAP,
    catalog_snapshot,
    get_template,
)
from double_miroir.app.prompt.compiler import PromptCompiler, PLATFORM_POLICY_V1
from double_miroir.app.prompt.versions import InstructionRegistry

__all__ = [
    "PromptCompiler",
    "PLATFORM_POLICY_V1",
    "InstructionRegistry",
    "CATALOG",
    "PHASE_MAP",
    "catalog_snapshot",
    "get_template",
]
