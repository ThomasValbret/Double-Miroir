"""Host-owned restricted execution scopes for mission workers.

A READ effect classification alone is not authority: some read-labelled tools
can discover unrelated sources or start expensive jobs. Use a named, minimal
allowlist and check it again at the actual invocation boundary.
"""
from __future__ import annotations

from uuid import UUID

from double_miroir.domain.errors import PolicyDeniedError
from double_miroir.domain.receipts import EffectClass
from double_miroir.app.run.production import PRODUCTION_MODES, MAX_FILE, safe_path

WORKSPACE_READ = frozenset({"workspace.read", "workspace.list"})
WORKSPACE_WRITE = frozenset({"workspace.write", "workspace.modify"})
WORKER_TOOLS = {"text": frozenset(), "public_research": frozenset({"search.cited", "research.evidence", "evidence.cite"}),
                "document": WORKSPACE_READ | WORKSPACE_WRITE,
                "code": WORKSPACE_READ | WORKSPACE_WRITE | {"code.exec"}}


def worker_effect(name):
    return EffectClass.WRITE_REVERSIBLE if name in WORKSPACE_WRITE or name == "code.exec" else EffectClass.READ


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
            if definition.effect_class == worker_effect(name):
                result.append(name)
    return result


def authorize_worker_tool(working, run, definition, payload, evidence=None):
    mode = mode_from_route(str(working.get("command_route") or ""))
    if mode is None:
        return
    if (definition.name not in WORKER_TOOLS[mode]
            or definition.effect_class != worker_effect(definition.name)):
        raise PolicyDeniedError("mission_worker_tool_not_authorized")
    if (payload.get("run_id") != str(run.id)
            or payload.get("profile_id") != str(run.profile_id)
            or payload.get("project_id") != (str(run.project_id) if run.project_id else None)):
        raise PolicyDeniedError("mission_worker_identity_mismatch")
    if mode in PRODUCTION_MODES:
        name = definition.name
        identity = {"run_id", "profile_id", "project_id"}
        fields = {"workspace.write": {"path", "content", "overwrite"},
                  "workspace.modify": {"path", "find", "replace", "count"},
                  "workspace.read": {"path"}, "workspace.list": set(),
                  "code.exec": {"source", "code", "files", "network_enabled"}}[name]
        if set(payload) - identity - fields:
            raise PolicyDeniedError("production_tool_extra_arguments")
        try:
            if name in WORKSPACE_READ | WORKSPACE_WRITE and name != "workspace.list":
                safe_path(payload.get("path"), prefixes=("out", "scratch") if name in WORKSPACE_WRITE else ("out", "scratch", "inputs"))
            if name == "code.exec" and (payload.get("network_enabled") or payload.get("files")):
                raise ValueError("network and implicit file staging forbidden")
            for key in ("content", "source", "code", "find", "replace"):
                if key in payload and (not isinstance(payload[key], str) or len(payload[key].encode()) > MAX_FILE):
                    raise ValueError("invalid or oversized content")
            if name == "workspace.modify" and not payload.get("find"):
                raise ValueError("empty search")
        except ValueError as exc:
            raise PolicyDeniedError("production_payload_out_of_scope") from exc
    if definition.name == "search.cited":
        query = payload.get("query")
        if (payload.get("source") != "web_public" or not isinstance(query, str)
                or not query.strip() or len(query) > 1000):
            raise PolicyDeniedError("mission_worker_public_search_only")

    if definition.name in {"research.evidence", "evidence.cite"}:
        # Even same-project sources from other runs are outside this worker.
        # Require a same-run public-search span (or its same-run reread).
        try:
            sid = UUID(str(payload.get("span_id")))
            span = evidence.get_span(sid)
            source = evidence.get_source(span.source_id)
            required = "search.cited" if definition.name == "research.evidence" else "research.evidence"
            if (source.metadata.get("family") != "web_public"
                    or payload.get("source_id") not in {None, str(source.id)}
                    or not any(e.span_id == sid and e.tool_name == required
                               for e in evidence.list_entries(run_id=run.id))):
                raise ValueError("span scope")
        except Exception as exc:
            raise PolicyDeniedError("mission_worker_evidence_not_admitted") from exc
