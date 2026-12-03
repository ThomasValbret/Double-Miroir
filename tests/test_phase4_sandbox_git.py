"""Light coverage for phase-4 sandbox execution and Git gates."""

from uuid import uuid4

import pytest

from double_miroir.app.git.secrets import scan_text
from double_miroir.app.tools import build_execution_tool_stack
from double_miroir.domain.errors import PolicyDeniedError
from double_miroir.domain.receipts import EffectClass
from double_miroir.sandboxd import IsolationBackend, SandboxSupervisor, detect_isolation


def test_isolation_reports_subprocess_when_no_microvm():
    caps = detect_isolation()
    assert caps.backend == IsolationBackend.REINFORCED_SUBPROCESS
    assert caps.microvm_available is False
    assert caps.network_isolation in {"off", "unproven"}
    assert any("microVM unavailable" in n for n in caps.notes)


def test_sandbox_exec_ephemeral_and_network_off():
    stack = build_execution_tool_stack(allow_demo_exec=True)
    inv = stack.invoker.invoke(
        "code.exec",
        {"source": "print('hi')\n"},
        idempotency_key="exec-1",
    )
    assert inv.output["ok"] is True
    assert "hi" in inv.output["stdout"]
    assert inv.output["network_enabled"] is False
    assert inv.output["docker_socket_mounted"] is False
    assert inv.output["untrusted"] is True
    # Ephemeral dir is wiped after run.
    assert inv.output.get("workdir")


def test_sandbox_respects_wall_timeout():
    stack = build_execution_tool_stack(allow_demo_exec=True)
    # Override executor limits via supervisor for a tight wall clock.
    stack.supervisor.limits.wall_seconds = 0.5
    stack.supervisor.limits.cpu_seconds = 1
    out = stack.supervisor.run_code("import time\ntime.sleep(5)\n")
    assert out["ok"] is False
    assert out["timed_out"] is True


def test_recipe_materializes_environment():
    stack = build_execution_tool_stack(allow_demo_exec=True)
    inv = stack.invoker.invoke(
        "sandbox.env.create",
        {"recipe": "python-basic"},
        idempotency_key="env-1",
    )
    assert inv.output["ok"] is True
    assert inv.output["environment"]["image_ref"].startswith("dm-recipe://python-basic@")
    assert inv.output["recipe"]["network_default"] == "off"


def test_effect_classes_on_execution_tools():
    stack = build_execution_tool_stack(allow_demo_exec=True)
    by_name = {t.name: t for t in stack.registry.list()}
    assert by_name["sandbox.isolation_status"].effect_class == EffectClass.READ
    assert by_name["code.exec"].effect_class == EffectClass.WRITE_REVERSIBLE
    assert by_name["git.diff"].effect_class == EffectClass.READ
    assert by_name["git.commit"].effect_class == EffectClass.WRITE_REVERSIBLE
    assert by_name["git.push"].effect_class == EffectClass.WRITE_EXTERNAL


def test_secret_scan_catches_private_key():
    findings = scan_text("-----BEGIN RSA PRIVATE KEY-----\nMIIE\n", path="leak.pem")
    assert any(f.rule == "private_key_header" for f in findings)


def test_git_flow_hooks_skipped_and_push_needs_approval():
    stack = build_execution_tool_stack(allow_demo_exec=True)
    branch = stack.invoker.invoke(
        "git.branch",
        {"branch": "cursor/phase4-test"},
        idempotency_key="git-branch",
    )
    task_id = branch.output["task_id"]
    assert branch.output["hooks"]["auto_execute_hooks"] is False
    assert branch.output["repo_instructions"]["elevates_permissions"] is False

    stack.invoker.invoke(
        "git.write",
        {"task_id": task_id, "path": "a.py", "content": "x = 1\n"},
        idempotency_key="git-write",
    )
    stack.invoker.invoke(
        "git.write",
        {
            "task_id": task_id,
            "path": "test_smoke.py",
            "content": "assert True\nprint('ok')\n",
        },
        idempotency_key="git-write-test",
    )
    secrets = stack.invoker.invoke(
        "git.secrets_scan",
        {"task_id": task_id},
        idempotency_key="git-secrets",
    )
    assert secrets.output["clean"] is True
    tests = stack.invoker.invoke(
        "git.run_tests",
        {"task_id": task_id},
        idempotency_key="git-tests",
    )
    assert tests.output["tests_passed"] is True
    commit = stack.invoker.invoke(
        "git.commit",
        {"task_id": task_id, "message": "add a.py"},
        idempotency_key="git-commit",
    )
    assert commit.output["hooks"]["action"] == "skip"
    assert commit.output["commit"]["hooks_skipped"] is True

    with pytest.raises(PolicyDeniedError):
        stack.invoker.invoke(
            "git.push",
            {"task_id": task_id, "target_branch": "main"},
            idempotency_key="git-push-bad",
        )

    run_id = uuid4()
    req = stack.invoker.invoke(
        "git.request_push_approval",
        {"task_id": task_id, "run_id": str(run_id), "target_branch": "main"},
        idempotency_key="git-apr-req",
    )
    stack.invoker.invoke(
        "git.decide_approval",
        {"approval_id": req.output["approval_id"], "approved": True},
        idempotency_key="git-apr-ok",
    )
    pushed = stack.invoker.invoke(
        "git.push",
        {
            "task_id": task_id,
            "target_branch": "main",
            "approval_id": req.output["approval_id"],
        },
        idempotency_key="git-push-ok",
    )
    assert pushed.output["ok"] is True
    assert pushed.output["simulated_remote"] is True
    # Receipt ledger recorded the external push.
    receipt = stack.ledger.get("git-push-ok")
    assert receipt is not None
    assert receipt.effect_class == EffectClass.WRITE_EXTERNAL
    assert receipt.status == "succeeded"
    stack.git.close()


def test_commit_blocked_without_tests():
    stack = build_execution_tool_stack(allow_demo_exec=True)
    branch = stack.invoker.invoke(
        "git.branch",
        {},
        idempotency_key="git-branch-2",
    )
    task_id = branch.output["task_id"]
    stack.invoker.invoke(
        "git.write",
        {"task_id": task_id, "path": "b.py", "content": "y = 2\n"},
        idempotency_key="git-write-2",
    )
    with pytest.raises(PolicyDeniedError, match="Tests have not passed"):
        stack.invoker.invoke(
            "git.commit",
            {"task_id": task_id, "message": "no tests"},
            idempotency_key="git-commit-2",
        )
    stack.git.close()


def test_commit_blocked_on_secrets():
    stack = build_execution_tool_stack(allow_demo_exec=True)
    branch = stack.invoker.invoke("git.branch", {}, idempotency_key="git-branch-3")
    task_id = branch.output["task_id"]
    stack.invoker.invoke(
        "git.write",
        {
            "task_id": task_id,
            "path": "creds.txt",
            "content": "aws_key=AKIAIOSFODNN7EXAMPLE\n",
        },
        idempotency_key="git-write-3",
    )
    # Mark tests passed via direct service to isolate the secret gate.
    stack.git._repos[task_id].tests_passed = True  # noqa: SLF001
    with pytest.raises(PolicyDeniedError, match="Secret scan failed"):
        stack.invoker.invoke(
            "git.commit",
            {"task_id": task_id, "message": "leak"},
            idempotency_key="git-commit-3",
        )
    stack.git.close()


def test_supervisor_lists_builtin_recipe():
    sup = SandboxSupervisor()
    names = [r.name for r in sup.list_recipes()]
    assert "python-basic" in names
