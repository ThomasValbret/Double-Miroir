"""Register phase-4 execution tools (sandbox + Git) on registry / policy / receipts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from double_miroir.app.git.service import GitTaskService
from double_miroir.app.tools.invoke import ToolInvoker
from double_miroir.app.tools.policy import ToolPolicy
from double_miroir.app.tools.receipts import ReceiptLedger
from double_miroir.app.tools.registry import ToolDefinition, ToolRegistry
from double_miroir.domain.receipts import EffectClass
from double_miroir.sandboxd.limits import ResourceLimits
from double_miroir.sandboxd.supervisor import SandboxSupervisor


@dataclass
class ExecutionToolStack:
    """Bundled sandbox + Git wiring for demos and the conversation layer."""

    registry: ToolRegistry
    policy: ToolPolicy
    ledger: ReceiptLedger
    invoker: ToolInvoker
    supervisor: SandboxSupervisor
    git: GitTaskService


def build_execution_tool_stack(
    *,
    allow_sensitive: bool = False,
    registry: ToolRegistry | None = None,
    ledger: ReceiptLedger | None = None,
    network_enabled: bool = False,
) -> ExecutionToolStack:
    supervisor = SandboxSupervisor(
        limits=ResourceLimits(network_enabled=network_enabled),
    )
    git = GitTaskService(sandbox=supervisor.executor)

    registry = registry or ToolRegistry()
    ledger = ledger or ReceiptLedger()

    def _code_exec(payload: dict[str, Any]) -> dict[str, Any]:
        source = payload.get("source") or payload.get("code")
        if not isinstance(source, str) or not source.strip():
            return {"ok": False, "error": "source required", "untrusted": True}
        env_id = payload.get("environment_id")
        files = payload.get("files") or {}
        workdir_files = {
            str(k): (v.encode("utf-8") if isinstance(v, str) else bytes(v))
            for k, v in files.items()
        }
        return supervisor.run_code(
            source,
            environment_id=UUID(env_id) if env_id else None,
            workdir_files=workdir_files or None,
            network_enabled=bool(payload.get("network_enabled", False)),
        )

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
        }

    def _isolation_status(_: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, **supervisor.isolation_status()}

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
                version="0.4.0",
                description="Report active isolation backend and documented limits.",
                effect_class=EffectClass.READ,
                idempotent=True,
            ),
            _isolation_status,
        ),
        (
            ToolDefinition(
                name="sandbox.env.create",
                version="0.4.0",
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
                version="0.4.0",
                description="Execute Python in an ephemeral sandbox (network off by default).",
                input_schema={
                    "type": "object",
                    "required": ["source"],
                    "properties": {
                        "source": {"type": "string"},
                        "files": {"type": "object"},
                        "environment_id": {"type": "string"},
                        "network_enabled": {"type": "boolean"},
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
    )
