"""Tool authorization — model proposes, policy decides."""

from __future__ import annotations

from collections.abc import Collection

from double_miroir.app.tools.registry import ToolDefinition, ToolRegistry
from double_miroir.domain.errors import PolicyDeniedError
from double_miroir.domain.permissions import require_policy_grant
from double_miroir.domain.receipts import EffectClass


class ToolPolicy:
    """External policy gate. Never trust the model to self-authorize."""

    def __init__(self, registry: ToolRegistry, *, allow_sensitive: bool = False) -> None:
        self.registry = registry
        self.allow_sensitive = allow_sensitive

    def authorize(
        self,
        tool_name: str,
        *,
        allowed: Collection[str] | None = None,
    ) -> ToolDefinition:
        try:
            definition = self.registry.get(tool_name)
        except KeyError as exc:
            raise PolicyDeniedError(f"Unknown tool '{tool_name}'") from exc

        if allowed is not None and tool_name not in allowed:
            require_policy_grant(
                False,
                tool_name=tool_name,
                reason="not_in_announced_allowlist",
            )

        if definition.effect_class == EffectClass.SENSITIVE and not self.allow_sensitive:
            require_policy_grant(False, tool_name=tool_name, reason="sensitive_requires_approval")

        if definition.requires_approval and not self.allow_sensitive:
            require_policy_grant(False, tool_name=tool_name, reason="approval_required")

        require_policy_grant(True, tool_name=tool_name)
        return definition
