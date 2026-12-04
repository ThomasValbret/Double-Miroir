"""Host-owned restricted execution scopes for mission workers.

A READ effect classification alone is not authority: some read-labelled tools
can discover unrelated sources or start expensive jobs. Use a named, minimal
allowlist and check it again at the actual invocation boundary.
"""
from __future__ import annotations

from double_miroir.domain.errors import PolicyDeniedError
from double_miroir.domain.receipts import EffectClass

WORKER_TOOLS = {"text": frozenset(), "public_research": frozenset({"search.cited"})}


def mode_from_route(route: str) -> str | None:
    if not route.startswith("mission-worker:"):
        return None
    parts = route.split(":")
    if len(parts) != 6 or parts[1] not in WORKER_TOOLS:
        raise ValueError("Invalid mission worker route")
    return parts[1]


def allowed_worker_tools(working, names, registry):
    mode = mode_from_route(str(working.get("command_route") or ""))
    if mode is None:
        return list(names)
    result = []
    for name in names:
        if name in WORKER_TOOLS[mode]:
            try:
                definition = registry.get(name)
            except KeyError:
                continue
            if definition.effect_class == EffectClass.READ:
                result.append(name)
    return result


def authorize_worker_tool(working, run, definition, payload):
    mode = mode_from_route(str(working.get("command_route") or ""))
    if mode is None:
        return
    if (definition.name not in WORKER_TOOLS[mode]
            or definition.effect_class != EffectClass.READ):
        raise PolicyDeniedError("mission_worker_tool_not_authorized")
    if (payload.get("run_id") != str(run.id)
            or payload.get("profile_id") != str(run.profile_id)
            or payload.get("project_id") != (str(run.project_id) if run.project_id else None)):
        raise PolicyDeniedError("mission_worker_identity_mismatch")
    if definition.name == "search.cited":
        query = payload.get("query")
        if (payload.get("source") != "web_public" or not isinstance(query, str)
                or not query.strip() or len(query) > 1000):
            raise PolicyDeniedError("mission_worker_public_search_only")
