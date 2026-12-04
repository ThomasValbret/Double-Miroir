"""Real Linux namespace qualification; mandatory in its dedicated CI job."""
import os
from pathlib import Path
from uuid import uuid4

import pytest

from double_miroir.sandboxd.isolation import detect_isolation, generated_code_execution_status
from double_miroir.sandboxd.linux import regular_files, LinuxSandboxError
from double_miroir.sandboxd.limits import ResourceLimits
from double_miroir.app.exec.workspace import RunWorkspace, WorkspaceExecError


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    if os.environ.get("DM_REQUIRE_BUBBLEWRAP") != "1":
        pytest.skip("real namespace qualification runs in dedicated Linux job")
    monkeypatch.setenv("DM_EXEC_BACKEND", "bubblewrap")
    monkeypatch.delenv("DM_EXEC_DEMO", raising=False)
    caps = detect_isolation()
    assert caps.driver_ready, caps.notes
    assert generated_code_execution_status(caps)["status"] == "available"
    return RunWorkspace(root=tmp_path / "workspaces", profile_id=uuid4(), capabilities=caps)


def test_real_python_and_file_verification(isolated, tmp_path, monkeypatch):
    marker = tmp_path / "host-secret"
    marker.write_text("HOST PRIVATE")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-not-for-guest")
    isolated.write("input.csv", "x\n20\n40\n")
    result = isolated.run_python(
        "import os,csv,pathlib\n"
        f"assert not os.path.exists({str(marker)!r})\n"
        "assert not os.getenv('OPENAI_API_KEY')\n"
        "assert not os.path.exists('/var/run/docker.sock')\n"
        "assert os.readlink('/proc/self/ns/net') != " + repr(os.readlink("/proc/self/ns/net")) + "\n"
        "rows=list(csv.DictReader(open('input.csv')))\n"
        "pathlib.Path('result.txt').write_text(str(sum(int(r['x']) for r in rows)))\n"
        "print('done')\n")
    assert result["ok"], result
    assert isolated.read("result.txt")["text"] == "60"
    assert result["guarantees"]["network"] == "kernel_network_namespace"
    assert not result.get("demo_limited")
    command = isolated.run_host_command("cat", argv=["result.txt"])
    assert command["ok"] and command["stdout"] == "60"


def test_rejects_guest_links_and_preserves_input(isolated):
    isolated.write("safe.txt", "original")
    result = isolated.run_python(
        "import os\nopen('safe.txt','w').write('modified')\nos.symlink('/etc/passwd','leak')\n")
    assert not result["ok"]
    assert isolated.read("safe.txt")["text"] == "original"
    assert not (isolated.root / "leak").exists()


def test_output_drained_without_pipe_deadlock(isolated):
    result = isolated.run_python("print('x'*200000)")
    assert result["ok"] and result["stdout_truncated"] and not result["timed_out"]


def test_regular_file_validation_refuses_links(tmp_path):
    marker = tmp_path / "outside"
    marker.write_text("private")
    root = tmp_path / "root"
    root.mkdir()
    (root / "leak").symlink_to(marker)
    with pytest.raises(LinuxSandboxError):
        regular_files(root, ResourceLimits())
