"""Evidence classification and isolation of the local qualification runner."""
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

runner = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "qualify_local.py"))


def test_local_qualification_does_not_inherit_credentials(monkeypatch, tmp_path):
    for name in ("DATABASE_URL", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
                 "DM_EXEC_DEMO", "DM_REQUIRE_DATABASE", "PYTEST_ADDOPTS", "HTTPS_PROXY",
                 "GIT_CONFIG_GLOBAL", "PGHOST", "PGPASSWORD"):
        monkeypatch.setenv(name, "PRIVATE_SENTINEL")
    env = runner["clean_environment"](tmp_path / "run", tmp_path / "source")
    assert "PRIVATE_SENTINEL" not in env.values()
    assert env["DM_RUN_LIVE_SMOKES"] == "0"
    assert env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"
    assert Path(env["HOME"]).is_dir() and Path(env["DM_DATA_ROOT"]).is_dir()


def test_local_qualification_distinguishes_pass_skip_and_failure(tmp_path):
    xml = tmp_path / "junit.xml"
    xml.write_text(
        '<testsuites><testsuite><testcase classname="tests.test_a" name="ok"/>'
        '<testcase classname="test_a" name="skipped"><skipped/></testcase>'
        '<testcase classname="test_a" name="bad"><failure/></testcase>'
        '<testcase classname="test_a" name="error"><error/></testcase>'
        '</testsuite></testsuites>', encoding="utf-8")
    counts, missing = runner["junit_result"](xml, [("test_a", "ok"), ("test_a", "skipped"),
                                                  ("test_a", "absent")])
    assert counts == {"passed": 1, "skipped": 1, "failed": 1, "errors": 1}
    assert missing == ["test_a::skipped", "test_a::absent"]


@pytest.mark.parametrize("mode", ["all_skip", "missing_witness", "timeout", "missing_xml", "pass"])
def test_local_qualification_receipt_is_not_exit_code_only(monkeypatch, tmp_path, mode):
    qualify = runner["qualify"]
    def fake_run(argv, **kwargs):
        if mode == "timeout":
            raise subprocess.TimeoutExpired(argv, 1)
        if mode != "missing_xml":
            path = Path(argv[argv.index("--junitxml") + 1])
            name = "other" if mode == "missing_witness" else "witness"
            marker = "<skipped/>" if mode == "all_skip" else ""
            path.write_text(f'<testsuite><testcase classname="test_a" name="{name}">'
                            f'{marker}</testcase></testsuite>', encoding="utf-8")
        return 0
    monkeypatch.setitem(qualify.__globals__, "run_command", fake_run)
    events = []
    passed = qualify("phase", ["tests"], [("test_a", "witness")],
                     source=tmp_path, env={}, root=tmp_path, timeout=1, emit=events.append)
    assert passed is (mode == "pass")
    assert events[0]["status"] == "started"
    assert (events[-1]["status"] == "passed") is passed
    if mode == "timeout":
        assert events[-1]["status"] == "timeout"
    if mode == "missing_xml":
        assert events[-1]["status"] == "unavailable_evidence"


def test_local_qualification_never_initializes_existing_cluster(monkeypatch, tmp_path):
    cls = runner["PrivatePostgres"]
    monkeypatch.setitem(cls.__init__.__globals__, "binary", lambda name, path: name)
    pg = cls(tmp_path, {}, None)
    pg.data.mkdir()
    witness = pg.data / "private"
    witness.write_text("KEEP")
    monkeypatch.setitem(cls.start.__globals__, "run_command",
                        lambda *a, **k: pytest.fail("existing cluster must not be touched"))
    with pytest.raises(RuntimeError, match="existing"):
        pg.start()
    assert witness.read_text() == "KEEP"
    assert pg.stop()


def test_local_qualification_archives_only_committed_source(tmp_path):
    import shutil
    if not shutil.which("git"):
        pytest.skip("git unavailable")
    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True,
                                       env=runner["git_environment"]())
    git("init")
    git("config", "user.name", "Qualification fixture")
    git("config", "user.email", "fixture@localhost")
    git("config", "commit.gpgsign", "false")
    (repo / "tracked").write_text("committed")
    git("add", "tracked")
    git("commit", "-m", "fixture")
    head = git("rev-parse", "HEAD").strip()
    (repo / "tracked").write_text("dirty")
    (repo / ".env").write_text("OPENAI_API_KEY=PRIVATE_SENTINEL")
    work = tmp_path / "work"
    work.mkdir()
    source = runner["archive_revision"](repo, work, head)
    assert (source / "tracked").read_text() == "committed"
    assert not (source / ".env").exists()
    assert not (source / ".git").exists()
