"""Register phase-4/Lot-4 execution tools (sandbox + workspace + Git)."""

from __future__ import annotations

import re
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from uuid import UUID, uuid4

from double_miroir.app.exec.workspace import (
    ALLOWED_HOST_COMMANDS,
    RunWorkspace,
    WorkspaceExecError,
    isolation_guarantees,
)
from double_miroir.app.git.service import GitTaskService
from double_miroir.app.tools.invoke import ToolInvoker
from double_miroir.app.tools.policy import ToolPolicy
from double_miroir.app.tools.receipts import ReceiptLedger
from double_miroir.app.tools.registry import ToolDefinition, ToolRegistry
from double_miroir.domain.receipts import EffectClass
from double_miroir.sandboxd.isolation import (
    demo_exec_allowed,
    generated_code_execution_status,
)
from double_miroir.sandboxd.limits import ResourceLimits
from double_miroir.sandboxd.supervisor import SandboxSupervisor
from double_miroir.sandboxd.executor import SandboxExecutionError

AssetRegistrar = Callable[..., dict[str, Any]]


@dataclass
class ExecutionToolStack:
    """Bundled sandbox + workspace + Git wiring for demos and the conversation layer."""

    registry: ToolRegistry
    policy: ToolPolicy
    ledger: ReceiptLedger
    invoker: ToolInvoker
    supervisor: SandboxSupervisor
    git: GitTaskService
    workspaces: dict[str, RunWorkspace] = field(default_factory=dict)
    workspace_root: Path = field(default_factory=lambda: Path(".dm-data") / "workspaces")
    asset_registrar: AssetRegistrar | None = None
    # Explicit demo path when OS backend is unproven (never implied).
    allow_demo_exec: bool = False


_FENCE_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_python_source(text: str) -> str:
    """Pull a python fence or treat the whole blob as source when it looks like code."""
    raw = (text or "").strip()
    if not raw:
        return ""
    match = _FENCE_RE.search(raw)
    if match:
        return match.group(1).strip() + "\n"
    # Heuristic: first line looks like code.
    first = raw.splitlines()[0].strip()
    if any(
        first.startswith(p)
        for p in ("import ", "from ", "print(", "def ", "class ", "for ", "with ", "#")
    ):
        return raw if raw.endswith("\n") else raw + "\n"
    # A prose task is not executable Python. The model must provide code.
    return ""



def build_execution_tool_stack(
    *,
    allow_sensitive: bool = False,
    registry: ToolRegistry | None = None,
    ledger: ReceiptLedger | None = None,
    network_enabled: bool = False,
    workspace_root: Path | None = None,
    asset_registrar: AssetRegistrar | None = None,
    allow_demo_exec: bool | None = None,
    production_scope: Callable[[dict[str, Any]], bool] | None = None,
    cancel_check: Callable[[UUID], bool] | None = None,
) -> ExecutionToolStack:
    supervisor = SandboxSupervisor(
        limits=ResourceLimits(network_enabled=network_enabled),
    )
    git = GitTaskService(sandbox=supervisor.executor)

    registry = registry or ToolRegistry()
    ledger = ledger or ReceiptLedger()
    root = Path(workspace_root or (Path(os.environ.get("DM_DATA_ROOT") or ".dm-data") / "workspaces"))
    root.mkdir(parents=True, exist_ok=True)
    workspaces: dict[str, RunWorkspace] = {}
    demo_ok = (
        bool(allow_demo_exec)
        if allow_demo_exec is not None
        else demo_exec_allowed()
    ) and supervisor.capabilities.backend.value == "reinforced_subprocess"

    def _ws_key(payload: dict[str, Any]) -> str:
        run_id = payload.get("run_id") or payload.get("workspace_id") or "default"
        profile = payload.get("profile_id") or "anon"
        return f"{profile}:{run_id}"

    def _workspace(payload: dict[str, Any]) -> RunWorkspace:
        key = _ws_key(payload)
        existing = workspaces.get(key)
        if existing is not None:
            return existing
        profile_raw = payload.get("profile_id")
        run_raw = payload.get("run_id")
        project_raw = payload.get("project_id")
        ws = RunWorkspace(
            root=root,
            profile_id=UUID(str(profile_raw)) if profile_raw else uuid4(),
            run_id=UUID(str(run_raw)) if run_raw else uuid4(),
            project_id=UUID(str(project_raw)) if project_raw else None,
            limits=supervisor.limits,
            capabilities=supervisor.capabilities,
        )
        workspaces[key] = ws
        return ws

    def _register_assets(
        payload: dict[str, Any],
        files_meta: list[dict[str, Any]],
        *,
        ws: RunWorkspace,
    ) -> list[dict[str, Any]]:
        if asset_registrar is None or (production_scope and production_scope(payload)):
            return []
        registered: list[dict[str, Any]] = []
        for meta in files_meta:
            try:
                blob = ws.resolve(meta["path"]).read_bytes()
            except Exception:  # noqa: BLE001
                continue
            last_err: Exception | None = None
            for attempt in range(3):
                try:
                    rec = asset_registrar(
                        actor=UUID(str(payload.get("profile_id") or ws.profile_id)),
                        profile_id=UUID(str(payload.get("profile_id") or ws.profile_id)),
                        filename=meta.get("name") or Path(meta["path"]).name,
                        content=blob,
                        content_type=meta.get("mime") or "application/octet-stream",
                        project_id=(
                            UUID(str(payload["project_id"]))
                            if payload.get("project_id")
                            else ws.project_id
                        ),
                        provenance={
                            "origin": "code.exec",
                            "run_id": str(ws.run_id),
                            "workspace_path": meta["path"],
                            "digest": meta.get("digest"),
                            "publish_attempt": attempt + 1,
                        },
                    )
                    if hasattr(rec, "to_dict"):
                        registered.append(rec.to_dict())
                    elif isinstance(rec, dict):
                        registered.append(rec)
                    last_err = None
                    break
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    continue
            if last_err is not None:
                registered.append(
                    {
                        "ok": False,
                        "error": str(last_err),
                        "path": meta.get("path"),
                        "digest": meta.get("digest"),
                        "publish_failed": True,
                    }
                )
        return registered

    def _code_exec(payload: dict[str, Any]) -> dict[str, Any]:
        gen = generated_code_execution_status(supervisor.capabilities)
        # Isolation opt-in belongs to the host, never to an untrusted tool payload.
        if gen["status"] != "available" and (not demo_ok or (production_scope and production_scope(payload))):
            return {
                "ok": False,
                "status": "unavailable",
                "error": gen.get("detail")
                or "generated-code execution unavailable without proven OS backend",
                "untrusted": True,
                "demo_limited": True,
                "guarantees": isolation_guarantees(limits=supervisor.limits, capabilities=supervisor.capabilities),
                "generated_code": gen,
            }
        source = payload.get("source") or payload.get("code")
        if not isinstance(source, str) or not source.strip():
            # Allow query/goal fallback for intent-driven tool loop.
            source = extract_python_source(str(payload.get("query") or ""))
        if not source or not str(source).strip():
            return {"ok": False, "status": "invalid_input", "untrusted": True,
                    "error": "Executable Python source required; natural-language query is not code"}
        env_id = payload.get("environment_id")
        files = payload.get("files") or {}
        workdir_files = {
            str(k): (v.encode("utf-8") if isinstance(v, str) else bytes(v))
            for k, v in files.items()
        }
        demo_marker = gen["status"] != "available"
        # Prefer path-scoped run workspace when profile/run present.
        if payload.get("run_id") or payload.get("profile_id") or payload.get("workspace_id"):
            try:
                ws = _workspace(payload)
                for rel, content in workdir_files.items():
                    ws.write(rel, content, overwrite=True)
                result = ws.run_python(
                    source,
                    network_enabled=bool(payload.get("network_enabled", False)),
                    cancel_check=(lambda: cancel_check(ws.run_id)) if cancel_check and production_scope and production_scope(payload) else None,
                )
                changed = list(result.get("files_changed") or [])
                assets = _register_assets(payload, changed, ws=ws)
                result["assets"] = assets
                result["environment_id"] = str(env_id) if env_id else None
                if demo_marker:
                    result["demo_limited"] = True
                    result["status"] = "demo_limited"
                    result["generated_code"] = gen
                return result
            except (WorkspaceExecError, SandboxExecutionError, PermissionError) as exc:
                return {
                    "ok": False,
                    "error": str(exc),
                    "untrusted": True,
                    "demo_limited": demo_marker,
                    "guarantees": isolation_guarantees(limits=supervisor.limits, capabilities=supervisor.capabilities),
                }
        # Ephemeral fallback (explicit demos / phase-4 tests).
        result = supervisor.run_code(
            source,
            environment_id=UUID(env_id) if env_id else None,
            workdir_files=workdir_files or None,
            network_enabled=bool(payload.get("network_enabled", False)),
        )
        if demo_marker:
            result["demo_limited"] = True
            result["status"] = "demo_limited"
            result["generated_code"] = gen
        return result

    def _workspace_write(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            ws = _workspace(payload)
            path = str(payload.get("path") or "")
            content = payload.get("content")
            if content is None:
                return {"ok": False, "error": "content required", "untrusted": True}
            if isinstance(content, str):
                data: bytes | str = content
            else:
                data = bytes(content)
            meta = ws.write(path, data, overwrite=bool(payload.get("overwrite", True)))
            return {"ok": True, "file": meta, "untrusted": True}
        except WorkspaceExecError as exc:
            return {"ok": False, "error": str(exc), "untrusted": True}

    def _workspace_read(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            ws = _workspace(payload)
            return ws.read(str(payload.get("path") or ""))
        except WorkspaceExecError as exc:
            return {"ok": False, "error": str(exc), "untrusted": True}

    def _workspace_modify(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            ws = _workspace(payload)
            return ws.modify(
                str(payload.get("path") or ""),
                find=str(payload.get("find") or ""),
                replace=str(payload.get("replace") or ""),
                count=int(payload.get("count") or 0),
            )
        except WorkspaceExecError as exc:
            return {"ok": False, "error": str(exc), "untrusted": True}

    def _workspace_list(payload: dict[str, Any]) -> dict[str, Any]:
        ws = _workspace(payload)
        return {"ok": True, "files": ws.list_files(), "untrusted": True}

    def _host_command(payload: dict[str, Any]) -> dict[str, Any]:
        gen = generated_code_execution_status(supervisor.capabilities)
        if gen["status"] != "available" and not demo_ok:
            return {
                "ok": False, "status": "unavailable", "untrusted": True,
                "error": "host.command requires a qualified execution backend",
                "generated_code": gen,
            }
        try:
            ws = _workspace(payload)
            command = str(payload.get("command") or payload.get("name") or "")
            argv = payload.get("argv") or payload.get("args") or []
            if not isinstance(argv, list):
                return {"ok": False, "error": "argv must be a list", "untrusted": True}
            result = ws.run_host_command(
                command,
                argv=[str(a) for a in argv],
                network_enabled=bool(payload.get("network_enabled", False)),
            )
            changed = list(result.get("files_changed") or [])
            result["assets"] = _register_assets(payload, changed, ws=ws)
            if gen["status"] != "available":
                result["demo_limited"] = True
                result["status"] = "demo_limited"
            return result
        except (WorkspaceExecError, SandboxExecutionError, PermissionError) as exc:
            return {
                "ok": False,
                "error": str(exc),
                "untrusted": True,
                "allowed": sorted(ALLOWED_HOST_COMMANDS),
                "guarantees": isolation_guarantees(limits=supervisor.limits, capabilities=supervisor.capabilities),
            }

    def _env_create(payload: dict[str, Any]) -> dict[str, Any]:
        recipe = payload.get("recipe", "python-basic")
        project_id = payload.get("project_id")
        env = supervisor.create_environment(
            recipe,
            project_id=UUID(project_id) if project_id else None,
            name=payload.get("name"),
        )
        return {
            "ok": True,
            "environment": env.model_dump(mode="json"),
            "isolation": supervisor.isolation_status(),
            "recipe": supervisor.catalog.get(recipe).as_public(),
            "guarantees": isolation_guarantees(limits=supervisor.limits, capabilities=supervisor.capabilities),
        }

    def _isolation_status(_: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, **isolation_guarantees(limits=supervisor.limits, capabilities=supervisor.capabilities)}

    def _git_branch(payload: dict[str, Any]) -> dict[str, Any]:
        return git.create_task_branch(
            task_id=payload.get("task_id"),
            branch_name=payload.get("branch"),
            seed_files=payload.get("seed_files"),
        )

    def _git_write(payload: dict[str, Any]) -> dict[str, Any]:
        return git.write_file(payload["task_id"], payload["path"], payload["content"])

    def _git_diff(payload: dict[str, Any]) -> dict[str, Any]:
        return git.review_diff(
            payload["task_id"],
            claimed_summary=payload.get("summary", ""),
        )

    def _git_secrets(payload: dict[str, Any]) -> dict[str, Any]:
        return git.scan_secrets(payload["task_id"])

    def _git_tests(payload: dict[str, Any]) -> dict[str, Any]:
        cmd = payload.get("command")
        return git.run_tests(payload["task_id"], test_command=cmd)

    def _git_commit(payload: dict[str, Any]) -> dict[str, Any]:
        run_id = payload.get("run_id")
        return git.commit(
            payload["task_id"],
            message=payload.get("message", "agent commit"),
            run_id=UUID(run_id) if run_id else None,
            require_tests=payload.get("require_tests", True),
            require_secret_scan=payload.get("require_secret_scan", True),
        )

    def _git_request_approval(payload: dict[str, Any]) -> dict[str, Any]:
        return git.request_push_approval(
            payload["task_id"],
            run_id=UUID(payload["run_id"]),
            target_branch=payload.get("target_branch"),
        )

    def _git_decide_approval(payload: dict[str, Any]) -> dict[str, Any]:
        approval = git.decide_approval(
            UUID(payload["approval_id"]),
            approved=bool(payload.get("approved", False)),
        )
        return {"ok": True, "approval": approval.model_dump(mode="json")}

    def _git_push(payload: dict[str, Any]) -> dict[str, Any]:
        approval_id = payload.get("approval_id")
        return git.push(
            payload["task_id"],
            approval_id=UUID(approval_id) if approval_id else None,
            target_branch=payload.get("target_branch"),
            remote=payload.get("remote", "origin"),
        )

    tools: list[tuple[ToolDefinition, Any]] = [
        (
            ToolDefinition(
                name="sandbox.isolation_status",
                version="0.4.1",
                description="Report active isolation backend and documented real guarantees.",
                effect_class=EffectClass.READ,
                idempotent=True,
            ),
            _isolation_status,
        ),
        (
            ToolDefinition(
                name="sandbox.env.create",
                version="0.4.1",
                description="Materialize a reproducible environment from a recipe.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "recipe": {"type": "string"},
                        "project_id": {"type": "string"},
                        "name": {"type": "string"},
                    },
                },
                effect_class=EffectClass.WRITE_REVERSIBLE,
                idempotent=False,
            ),
            _env_create,
        ),
        (
            ToolDefinition(
                name="code.exec",
                version="0.4.2",
                description=(
                    "Execute Python when a proven OS isolation backend is available. "
                    "Without microVM, status is unavailable unless an explicit demo "
                    "path is enabled (demo_limited). Returns stdout/stderr/status/files."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "source": {"type": "string"},
                        "code": {"type": "string"},
                        "query": {"type": "string"},
                        "files": {"type": "object"},
                        "environment_id": {"type": "string"},
                        "network_enabled": {"type": "boolean"},
                        "run_id": {"type": "string"},
                        "profile_id": {"type": "string"},
                        "project_id": {"type": "string"},
                    },
                },
                effect_class=EffectClass.WRITE_REVERSIBLE,
                timeout_seconds=60,
                idempotent=False,
            ),
            _code_exec,
        ),
        (
            ToolDefinition(
                name="workspace.write",
                version="0.4.1",
                description="Write a file inside the path-scoped run workspace.",
                input_schema={
                    "type": "object",
                    "required": ["path", "content"],
                    "properties": {
                        "path": {"type": "string"},
                        "content": {"type": "string"},
                        "overwrite": {"type": "boolean"},
                        "run_id": {"type": "string"},
                        "profile_id": {"type": "string"},
                    },
                },
                effect_class=EffectClass.WRITE_REVERSIBLE,
                idempotent=False,
            ),
            _workspace_write,
        ),
        (
            ToolDefinition(
                name="workspace.read",
                version="0.4.1",
                description="Read a file from the path-scoped run workspace (path traversal refused).",
                input_schema={
                    "type": "object",
                    "required": ["path"],
                    "properties": {
                        "path": {"type": "string"},
                        "run_id": {"type": "string"},
                        "profile_id": {"type": "string"},
                    },
                },
                effect_class=EffectClass.READ,
                idempotent=True,
            ),
            _workspace_read,
        ),
        (
            ToolDefinition(
                name="workspace.modify",
                version="0.4.1",
                description="Find/replace inside a workspace file.",
                input_schema={
                    "type": "object",
                    "required": ["path", "find", "replace"],
                    "properties": {
                        "path": {"type": "string"},
                        "find": {"type": "string"},
                        "replace": {"type": "string"},
                        "count": {"type": "integer"},
                        "run_id": {"type": "string"},
                        "profile_id": {"type": "string"},
                    },
                },
                effect_class=EffectClass.WRITE_REVERSIBLE,
                idempotent=False,
            ),
            _workspace_modify,
        ),
        (
            ToolDefinition(
                name="workspace.list",
                version="0.4.1",
                description="List files in the path-scoped run workspace.",
                effect_class=EffectClass.READ,
                idempotent=True,
            ),
            _workspace_list,
        ),
        (
            ToolDefinition(
                name="host.command",
                version="0.4.1",
                description=(
                    "Run a declared host command inside the workspace "
                    f"(allowlist: {', '.join(sorted(ALLOWED_HOST_COMMANDS))})."
                ),
                input_schema={
                    "type": "object",
                    "required": ["command"],
                    "properties": {
                        "command": {"type": "string"},
                        "argv": {"type": "array", "items": {"type": "string"}},
                        "network_enabled": {"type": "boolean"},
                        "run_id": {"type": "string"},
                        "profile_id": {"type": "string"},
                    },
                },
                effect_class=EffectClass.WRITE_REVERSIBLE,
                timeout_seconds=60,
                idempotent=False,
            ),
            _host_command,
        ),
        (
            ToolDefinition(
                name="git.branch",
                version="0.4.0",
                description="Create a dedicated task branch (never a protected branch).",
                effect_class=EffectClass.WRITE_REVERSIBLE,
                idempotent=False,
            ),
            _git_branch,
        ),
        (
            ToolDefinition(
                name="git.write",
                version="0.4.0",
                description="Write a file in the task worktree.",
                effect_class=EffectClass.WRITE_REVERSIBLE,
                idempotent=False,
            ),
            _git_write,
        ),
        (
            ToolDefinition(
                name="git.diff",
                version="0.4.0",
                description="Review the task branch diff against the seed baseline.",
                effect_class=EffectClass.READ,
                idempotent=True,
            ),
            _git_diff,
        ),
        (
            ToolDefinition(
                name="git.secrets_scan",
                version="0.4.0",
                description="Basic secret scan of the task worktree.",
                effect_class=EffectClass.READ,
                idempotent=True,
            ),
            _git_secrets,
        ),
        (
            ToolDefinition(
                name="git.run_tests",
                version="0.4.0",
                description="Run tests for the task inside the sandbox.",
                effect_class=EffectClass.WRITE_REVERSIBLE,
                timeout_seconds=120,
                idempotent=False,
            ),
            _git_tests,
        ),
        (
            ToolDefinition(
                name="git.commit",
                version="0.4.0",
                description="Commit after tests + secret scan; repo hooks are not executed.",
                effect_class=EffectClass.WRITE_REVERSIBLE,
                idempotent=False,
            ),
            _git_commit,
        ),
        (
            ToolDefinition(
                name="git.request_push_approval",
                version="0.4.0",
                description="Open an Approval for push (required toward protected branches).",
                effect_class=EffectClass.READ,
                idempotent=False,
            ),
            _git_request_approval,
        ),
        (
            ToolDefinition(
                name="git.decide_approval",
                version="0.4.0",
                description="Record a human/policy decision on a pending push Approval.",
                effect_class=EffectClass.WRITE_REVERSIBLE,
                idempotent=False,
            ),
            _git_decide_approval,
        ),
        (
            ToolDefinition(
                name="git.push",
                version="0.4.0",
                description=(
                    "Push task branch (WRITE_EXTERNAL / receipt). "
                    "Protected targets require an approved Approval entity."
                ),
                effect_class=EffectClass.WRITE_EXTERNAL,
                requires_approval=False,
                idempotent=True,
            ),
            _git_push,
        ),
    ]

    for definition, handler in tools:
        # register() overwrites — safe when merging onto the chat registry.
        registry.register(definition, handler=handler)

    policy = ToolPolicy(registry, allow_sensitive=allow_sensitive)
    invoker = ToolInvoker(registry, policy, ledger)
    return ExecutionToolStack(
        registry=registry,
        policy=policy,
        ledger=ledger,
        invoker=invoker,
        supervisor=supervisor,
        git=git,
        workspaces=workspaces,
        workspace_root=root,
        asset_registrar=asset_registrar,
        allow_demo_exec=demo_ok,
    )
