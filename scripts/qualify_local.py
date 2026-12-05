#!/usr/bin/env python3
"""Offline qualification of a committed Double-Miroir revision, without GitHub Actions."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import xml.etree.ElementTree as ET

PG_TESTS = [
    "test_realign_sources_durables.py", "test_chat_reliability.py",
    "test_chat_personal_controls.py", "test_multi_chat_runtime.py",
    "test_multi_chat_memory.py", "test_multi_chat_ui.py",
    "test_live_context_authority.py", "test_native_model_controls.py",
    "test_memory_project_lifecycle.py", "test_product_audit_ui.py",
    "test_agentic_chat.py", "test_mission_supervisor.py",
    "test_mission_production.py", "test_mission_dag.py",
    "test_mission_autonomy.py", "test_mission_cognition.py",
    "test_multi_run_missions.py", "test_durable_missions.py",
    "test_post_129fac8_partie_iv_pg.py", "test_realign_lot_cout.py",
]
BROWSER_TESTS = [
    "test_mission_supervisor.py::test_browser_chat_to_document_mission",
    "test_product_audit_ui.py::test_browser_offline_login_render_and_scope",
    "test_multi_chat_ui.py::test_browser_multi_chat_real_cycle",
]
ISOLATION_TESTS = [
    "test_linux_isolation.py",
    "test_mission_production.py",
    "test_terminal_journey.py",
]
PG_REQUIRED = [
    ("test_mission_supervisor", "test_postgres_inspection_is_read_only_and_mission_scoped"),
    ("test_multi_chat_ui", "test_pg_multi_overview_sources_and_read_only_stream"),
    ("test_product_audit_ui", "test_postgres_run_diagnostics_owner_only_and_no_executor"),
]
ISOLATION_REQUIRED = [
    ("test_linux_isolation", "test_real_python_and_file_verification"),
    ("test_linux_isolation", "test_rejects_guest_links_and_preserves_input"),
    ("test_linux_isolation", "test_output_drained_without_pipe_deadlock"),
    ("test_terminal_journey", "test_tui_three_turns_image_execution_and_context"),
]


def clean_environment(root: Path, source: Path) -> dict[str, str]:
    # Allowlist OS necessities, never inherit DSNs, DM_ settings, API keys,
    # proxies, credential helpers, pytest options or user's home/config.
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    root.mkdir(exist_ok=True)
    for name in ("home", "tmp", "config", "cache", "data"):
        (root / name).mkdir(exist_ok=True)
    env.update({
        "HOME": str(root / "home"), "USERPROFILE": str(root / "home"),
        "TMPDIR": str(root / "tmp"), "TMP": str(root / "tmp"), "TEMP": str(root / "tmp"),
        "XDG_CONFIG_HOME": str(root / "config"), "XDG_CACHE_HOME": str(root / "cache"),
        "XDG_DATA_HOME": str(root / "data"), "DM_DATA_ROOT": str(root / "data"),
        "APPDATA": str(root / "config"), "LOCALAPPDATA": str(root / "cache"),
        "PYTHONPATH": str(source / "src"), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "NO_PROXY": "127.0.0.1,localhost,::1", "no_proxy": "127.0.0.1,localhost,::1",
        "DM_RUN_LIVE_SMOKES": "0", "DM_ASR_MODE": "preview", "DM_TTS_MODE": "preview",
    })
    return env


def run_command(argv, *, cwd, env, timeout, stdout=None):
    """Bound each subprocess; kill its POSIX process group on interruption."""
    process = subprocess.Popen(
        [str(x) for x in argv], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
        stdout=stdout, stderr=subprocess.STDOUT if stdout is not None else None,
        start_new_session=os.name == "posix",
    )
    try:
        return process.wait(timeout=timeout)
    except BaseException:
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            process.kill()
        process.wait()
        raise


def junit_result(path: Path, required=()):
    """Never infer success from pytest exit 0 alone (all tests may skip)."""
    root = ET.parse(path).getroot()
    counts = dict(passed=0, skipped=0, failed=0, errors=0)
    passed = set()
    for case in root.iter("testcase"):
        if case.find("error") is not None:
            counts["errors"] += 1
        elif case.find("failure") is not None:
            counts["failed"] += 1
        elif case.find("skipped") is not None:
            counts["skipped"] += 1
        else:
            counts["passed"] += 1
            module = case.get("classname", "").rsplit(".", 1)[-1]
            passed.add((module, case.get("name", "")))
    missing = [f"{module}::{name}" for module, name in required if (module, name) not in passed]
    return counts, missing


def qualify(name, selectors, required, *, source, env, root, timeout, emit):
    report = root / f"{name}.xml"
    start = time.monotonic()
    emit({"phase": name, "status": "started"})
    result = {"phase": name, "status": "failed"}
    try:
        rc = run_command(
            [sys.executable, "-m", "pytest", "-q", "--junitxml", report, *selectors],
            cwd=source, env=env, timeout=timeout,
        )
        result["exit_code"] = rc
        counts, missing = junit_result(report, required)
        result.update(counts=counts, missing_witnesses=missing)
        if rc == 0 and counts["passed"] and not counts["failed"] and not counts["errors"] and not missing:
            result["status"] = "passed"
    except subprocess.TimeoutExpired:
        result["status"] = "timeout"
    except (OSError, ET.ParseError):
        result["status"] = "unavailable_evidence"
    result["seconds"] = round(time.monotonic() - start, 3)
    emit(result)
    return result["status"] == "passed"


def binary(name, pg_bin):
    if pg_bin is not None:
        path = pg_bin / name
        if path.is_file() and os.access(path, os.X_OK):
            return str(path.resolve())
        raise RuntimeError(f"missing PostgreSQL executable: {name}")
    found = shutil.which(name)
    if found is None:
        raise RuntimeError(f"missing PostgreSQL executable: {name} (use --pg-bin)")
    return found


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class PrivatePostgres:
    """Own only a new temporary cluster; never migrate or stop an existing DB."""

    def __init__(self, root, env, pg_bin):
        self.root, self.env = root, env
        self.initdb = binary("initdb", pg_bin)
        self.pg_ctl = binary("pg_ctl", pg_bin)
        self.data = root / "pg"
        self.log = root / "postgres.log"
        self.port = free_port()
        self.password = secrets.token_hex(24)
        self.started = False

    def start(self):
        if self.data.exists():
            raise RuntimeError("refusing existing PostgreSQL cluster")
        # No password on argv and no trust authentication on TCP.
        pwfile = self.root / "pg-password"
        with pwfile.open("x", encoding="ascii") as f:
            os.chmod(pwfile, 0o600)
            f.write(self.password + "\n")
        try:
            rc = run_command(
                [self.initdb, "-D", self.data, "-U", "dm_qualification",
                 "--auth-host=scram-sha-256", "--auth-local=peer",
                 "--pwfile", pwfile, "--encoding=UTF8", "--no-locale"],
                cwd=self.root, env=self.env, timeout=120,
            )
        finally:
            pwfile.unlink(missing_ok=True)
        if rc != 0:
            raise RuntimeError("initdb failed")
        # Disable Unix socket creation: only random loopback port, SCRAM.
        options = f"-h 127.0.0.1 -p {self.port} -c unix_socket_directories="
        self.started = True  # cleanup attempted even if startup is uncertain
        rc = run_command(
            [self.pg_ctl, "-D", self.data, "-l", self.log,
             "-o", options, "-w", "-t", "45", "start"],
            cwd=self.root, env=self.env, timeout=60,
        )
        if rc != 0:
            raise RuntimeError("private PostgreSQL startup failed")
        return (f"postgresql://dm_qualification:{self.password}"
                f"@127.0.0.1:{self.port}/postgres")

    def stop(self):
        if not self.started:
            return True
        rc = run_command(
            [self.pg_ctl, "-D", self.data, "-m", "fast", "-w", "-t", "45", "stop"],
            cwd=self.root, env=self.env, timeout=60,
        )
        return rc == 0 or not (self.data / "postmaster.pid").exists()


def git_environment():
    return {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}


def archive_revision(repo, root, revision):
    archive = root / "source.tar"
    with archive.open("wb") as stream:
        subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", revision],
                       stdout=stream, check=True, timeout=120, env=git_environment())
    source = root / "source"
    source.mkdir()
    with tarfile.open(archive) as tar:
        tar.extractall(source, filter="data")
    archive.unlink()
    return source


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=["unit", "full-linux"], default="unit")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--pg-bin", type=Path, help="directory with initdb and pg_ctl")
    parser.add_argument("--browser-cache", type=Path, help="explicit preinstalled Playwright browser cache")
    parser.add_argument("--timeout", type=int, default=1800, help="seconds per pytest phase")
    parser.add_argument("--report", type=Path, required=True, help="new JSONL receipt file")
    args = parser.parse_args(argv)
    if sys.version_info < (3, 12) or args.timeout < 1:
        parser.error("Python >=3.12 and positive timeout required")
    if args.suite == "full-linux" and sys.platform != "linux":
        parser.error("full-linux requires Linux; use unit on other systems")
    if args.suite == "full-linux" and os.geteuid() == 0:
        parser.error("run full-linux as a non-root user")
    repo = args.repo.resolve()
    revision = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True, timeout=15, env=git_environment()
    ).strip()
    with args.report.open("x", encoding="utf-8") as receipt:
        def emit(row):
            receipt.write(json.dumps({"time_utc": datetime.now(timezone.utc).isoformat(), **row},
                                     sort_keys=True) + "\n")
            receipt.flush()
            os.fsync(receipt.fileno())

        emit({"schema": 1, "revision": revision, "suite": args.suite,
              "python": platform.python_version(), "platform": platform.platform(),
              "live_provider_quality": "not_tested",
              "native_installers": "not_tested", "source": "git_archive_HEAD"})
        root = Path(tempfile.mkdtemp(prefix="dm-qualification-"))
        pg = None
        success = False
        keep_root = False
        try:
            source = archive_revision(repo, root, revision)
            archived_launcher = source / "scripts" / "qualify_local.py"
            launcher = Path(__file__).read_text(encoding="utf-8")
            if archived_launcher.read_text(encoding="utf-8") != launcher:
                raise RuntimeError("launcher differs from committed revision")
            emit({"phase": "source", "status": "passed",
                  "launcher_sha256": hashlib.sha256(launcher.encode()).hexdigest()})
            env = clean_environment(root, source)
            def phase(name, selectors, required=(), settings=None):
                phase_env = clean_environment(root / name, source)
                if args.browser_cache:
                    phase_env["PLAYWRIGHT_BROWSERS_PATH"] = str(args.browser_cache.resolve())
                return qualify(name, selectors, required, source=source,
                               env={**phase_env, **(settings or {})}, root=root,
                               timeout=args.timeout, emit=emit)
            success = phase("unit", ["tests"])
            if args.suite == "full-linux":
                pg = PrivatePostgres(root, env, args.pg_bin)
                dsn = pg.start()
                db = {"DATABASE_URL": dsn, "DM_REQUIRE_DATABASE": "1",
                      "DM_ALLOW_PLAIN_PASSWORD": "1"}
                emit({"phase": "migrations", "status": "started"})
                # DSN in environment, not argv, and only the disposable cluster.
                # Suppress migration output: no DSN or local secrets in receipt.
                with (root / "migration.log").open("wb") as log:
                    rc = run_command([sys.executable, "-m", "double_miroir.cli", "migrate"],
                                     cwd=source, env={**env, **db}, timeout=120, stdout=log)
                emit({"phase": "migrations", "status": "passed" if rc == 0 else "failed",
                      "exit_code": rc})
                if rc != 0:
                    raise RuntimeError("migration failed")
                success = phase("postgres", ["tests/" + p for p in PG_TESTS],
                                PG_REQUIRED, db) and success
                browser_required = [(p.split(".py::")[0], p.split("::")[1])
                                    for p in BROWSER_TESTS]
                success = phase("browser", ["tests/" + p for p in BROWSER_TESTS],
                                browser_required, {**db, "DM_REQUIRE_MISSION_BROWSER": "1"}) and success
                success = phase("isolation", ["tests/" + p for p in ISOLATION_TESTS],
                                ISOLATION_REQUIRED, {**db, "DM_EXEC_BACKEND": "bubblewrap",
                                                     "DM_REQUIRE_BUBBLEWRAP": "1"}) and success
        except (OSError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            # No exception message: subprocess details can contain private paths.
            emit({"phase": "harness", "status": "aborted", "category": type(exc).__name__})
            success = False
        finally:
            if pg is not None:
                try:
                    stopped = pg.stop()
                except (OSError, subprocess.SubprocessError, KeyboardInterrupt):
                    stopped = False
                emit({"phase": "postgres_cleanup", "status": "passed" if stopped else "failed"})
                if not stopped:
                    # Do not delete the live cluster. Path is printed locally only.
                    print(f"PostgreSQL cleanup uncertain; retained {root}", file=sys.stderr)
                    keep_root = True
                    success = False
            if not keep_root:
                try:
                    shutil.rmtree(root)
                except OSError:
                    emit({"phase": "cleanup", "status": "failed"})
                    success = False
            emit({"phase": "summary", "status": "passed" if success else "failed",
                  "scope": args.suite, "not_equivalent_to_all_ci_jobs": True})
        return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
