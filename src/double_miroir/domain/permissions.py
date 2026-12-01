"""Permission and trust helpers.

Invariant: tool / retrieved content cannot escalate privileges.
Invariant: the model proposes; policy decides.
"""

from __future__ import annotations

from typing import Any

from double_miroir.domain.errors import PolicyDeniedError, UntrustedContentError


# Keys that untrusted content must never be allowed to set on system state.
_FORBIDDEN_ESCALATION_KEYS = frozenset(
    {
        "permissions",
        "budget",
        "max_steps",
        "max_cost_usd",
        "tool_grants",
        "system_prompt",
        "policy_override",
        "approval_bypass",
    }
)


def assert_untrusted_payload(payload: dict[str, Any], *, source: str = "tool") -> None:
    """Reject payloads that try to smuggle privilege escalations."""
    for key in payload:
        if key.lower() in _FORBIDDEN_ESCALATION_KEYS or key.lower().startswith("system_"):
            raise UntrustedContentError(
                f"Untrusted {source} content attempted to set privileged key '{key}'"
            )


def require_policy_grant(granted: bool, *, tool_name: str, reason: str = "") -> None:
    """The model proposes tool use; policy must grant before ACT."""
    if not granted:
        msg = f"Policy denied tool '{tool_name}'"
        if reason:
            msg = f"{msg}: {reason}"
        raise PolicyDeniedError(msg)
