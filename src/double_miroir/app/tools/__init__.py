"""Tool registry, policy gate, and idempotent receipt ledger."""

from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.app.tools.invoke import ToolInvoker
from double_miroir.app.tools.policy import ToolPolicy
from double_miroir.app.tools.receipts import ReceiptLedger
from double_miroir.app.tools.registry import ToolDefinition, ToolRegistry

__all__ = [
    "EvidenceRegister",
    "ExecutionToolStack",
    "Phase6ToolStack",
    "ReadToolStack",
    "ReceiptLedger",
    "ToolDefinition",
    "ToolInvoker",
    "ToolPolicy",
    "ToolRegistry",
    "build_execution_tool_stack",
    "build_phase6_tool_stack",
    "build_read_tool_stack",
]


def __getattr__(name: str):
    # Lazy exports avoid circular imports (research ↔ tools ↔ builtin).
    if name in {"ReadToolStack", "build_read_tool_stack"}:
        from double_miroir.app.tools.builtin import ReadToolStack, build_read_tool_stack

        return {
            "ReadToolStack": ReadToolStack,
            "build_read_tool_stack": build_read_tool_stack,
        }[name]
    if name in {"ExecutionToolStack", "build_execution_tool_stack"}:
        from double_miroir.app.tools.execution import (
            ExecutionToolStack,
            build_execution_tool_stack,
        )

        return {
            "ExecutionToolStack": ExecutionToolStack,
            "build_execution_tool_stack": build_execution_tool_stack,
        }[name]
    if name in {"Phase6ToolStack", "build_phase6_tool_stack"}:
        from double_miroir.app.tools.phase6 import Phase6ToolStack, build_phase6_tool_stack

        return {
            "Phase6ToolStack": Phase6ToolStack,
            "build_phase6_tool_stack": build_phase6_tool_stack,
        }[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
