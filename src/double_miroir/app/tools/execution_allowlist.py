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
# research.deep is announced for documentary turns; auto-run stays search.cited
# for simple web needs (see IntentRoute.tool_names / announced_tool_names).
CHAT_SUPPORTED_TOOLS: tuple[str, ...] = (
    "search.cited",
    "research.deep",
    "research.status",
    "research.evidence",
    "evidence.cite",
    "research.cancel",
    "files.read",
    "memory.recall",
) + CODE_ANNOUNCED_TOOLS + ("observation.read", "agent.delegate")
