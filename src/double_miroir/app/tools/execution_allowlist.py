"""Announced execution tools — model may only call what was announced."""

from __future__ import annotations

# Tools offered for code/workspace turns (announced + pack-supported).
# Auto-run intent loop still uses IntentRoute.tool_names() (subset).
CODE_ANNOUNCED_TOOLS: tuple[str, ...] = (
    "code.exec",
    "workspace.write",
    "workspace.read",
    "workspace.modify",
    "workspace.list",
    "host.command",
    "sandbox.isolation_status",
)

# Pack-level supported set: chat tools + confined execution surface.
CHAT_SUPPORTED_TOOLS: tuple[str, ...] = (
    "search.cited",
    "files.read",
    "memory.recall",
) + CODE_ANNOUNCED_TOOLS
