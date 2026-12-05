"""Legacy installer DB selection: execute the shell script with fixture commands."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

pytestmark = pytest.mark.skipif(os.name != "posix" or not shutil.which("bash"),
                                reason="POSIX installer")


def run_installer(tmp_path, env_text, *, dsn=None, mode=None, fail=False, docker=False):
    root = tmp_path / "checkout"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    source = Path(__file__).resolve().parents[1] / "scripts" / "install.sh"
    shutil.copyfile(source, scripts / "install.sh")
    bin_dir = root / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "activate").write_text('export PATH="' + str(bin_dir) + ':$PATH"\n')
    (root / ".env").write_text(env_text)
    cert = root / ".dm-data" / "certs"
    cert.mkdir(parents=True)
    for name in ("cert.pem", "key.pem"):
        (cert / name).touch()
    log = tmp_path / "commands"
    def stub(name, text):
        p = bin_dir / name
        p.write_text("#!/bin/sh\n" + text)
        p.chmod(0o755)
    stub("pip", "exit 0\n")
    stub("python3", "exit 0\n")
    stub("dm", 'printf "%s|%s\\n" "$1" "$DATABASE_URL" >> "$TEST_LOG"\n'
         'if [ "$1" = migrate ] && [ "$TEST_FAIL" = 1 ]; then exit 1; fi\nexit 0\n')
    if docker:
        stub("docker", 'printf "docker|%s\\n" "$*" >> "$TEST_LOG"\nexit 0\n')
        stub("seq", "echo 1\n")
    env = {"PATH": str(bin_dir), "TEST_LOG": str(log),
           "TEST_FAIL": str(int(fail)), "PYTHON": str(bin_dir / "python3")}
    if dsn is not None:
        env["DATABASE_URL"] = dsn
    if mode is not None:
        env["DM_INSTALL_DB_MODE"] = mode
    # The script uses dirname before activating the venv. Provide only that
    # executable, not the host PATH (Docker on the test host is irrelevant).
    (bin_dir / "dirname").symlink_to(shutil.which("dirname"))
    result = subprocess.run([shutil.which("bash"), str(scripts / "install.sh")],
                            env=env, text=True, capture_output=True, timeout=15)
    return result, log.read_text().splitlines() if log.exists() else []


def test_native_dsn_wins_over_old_env_and_no_docker(tmp_path):
    result, calls = run_installer(tmp_path, "DATABASE_URL=postgresql://old:5432/db\n",
                                  dsn="postgresql:///double_miroir")
    assert result.returncode == 0, result.stderr
    assert calls == [f"{cmd}|postgresql:///double_miroir"
                     for cmd in ("migrate", "seed-admin", "serve")]


def test_missing_docker_and_dsn_refuses_volatile_start(tmp_path):
    result, calls = run_installer(tmp_path, "")
    assert result.returncode != 0
    assert "Docker Compose unavailable" in result.stderr
    assert calls == []


def test_unreachable_configured_db_does_not_seed_or_serve(tmp_path):
    result, calls = run_installer(tmp_path, "DATABASE_URL=postgresql:///missing\n", fail=True)
    assert result.returncode != 0
    assert "No volatile fallback" in result.stderr
    assert calls == ["migrate|postgresql:///missing"]


def test_configured_db_not_replaced_by_docker(tmp_path):
    result, calls = run_installer(tmp_path, "DATABASE_URL=postgresql:///existing\n",
                                  mode="docker", docker=True)
    assert result.returncode != 0
    assert calls == []


def test_docker_auto_mode_waits_and_migrates(tmp_path):
    result, calls = run_installer(tmp_path, "", docker=True)
    assert result.returncode == 0, result.stderr
    assert calls[:3] == ["docker|compose version", "docker|compose up -d db",
                         "docker|compose exec -T db pg_isready -U double_miroir -d double_miroir"]
    assert [c.split("|")[0] for c in calls[3:]] == ["migrate", "seed-admin", "serve"]
