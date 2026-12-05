"""Sandboxed code execution with ephemeral FS and resource limits."""

from __future__ import annotations

import os
try:
    import resource
except ImportError:  # Windows has no POSIX rlimits.
    resource = None
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from double_miroir.sandboxd.isolation import IsolationBackend, IsolationCapabilities, detect_isolation
from double_miroir.sandboxd.limits import DEFAULT_LIMITS, ResourceLimits


class SandboxExecutionError(RuntimeError):
    """Raised when the sandbox rejects or fails an execution."""


class SandboxExecutor:
    """Run untrusted code under the active isolation backend.

    Network is off by default (policy). Hooks from guest repos are never run
    here — callers must use the Git tools for VCS operations.
    """

    def __init__(
        self,
        *,
        limits: ResourceLimits | None = None,
        capabilities: IsolationCapabilities | None = None,
    ) -> None:
        self.limits = limits or DEFAULT_LIMITS
        self.capabilities = capabilities or detect_isolation()
        self._active: dict[str, subprocess.Popen[bytes]] = {}
        self._active_lock = threading.Lock()

    def cancel_run(self, run_key: str) -> bool:
        """Kill the active process group for ``run_key`` if still running."""
        with self._active_lock:
            proc = self._active.get(str(run_key))
        if proc is None or proc.poll() is not None:
            return False
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except OSError:
                return False
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.kill()
                except OSError:
                    pass
        return True

    def execute_python(
        self,
        source: str,
        *,
        workdir: Path | None = None,
        workdir_files: dict[str, bytes] | None = None,
        argv: list[str] | None = None,
        env: dict[str, str] | None = None,
        cleanup: bool | None = None,
        run_key: str | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Execute a Python source snippet in an ephemeral or provided workspace."""
        if self.capabilities.backend == IsolationBackend.MICROVM:
            # MicroVM path is reserved; CI falls through until a real driver lands.
            raise SandboxExecutionError(
                "microVM backend selected but driver not implemented in this build"
            )
        return self._run_subprocess_python(
            source,
            workdir=workdir,
            workdir_files=workdir_files if workdir_files is not None else {},
            argv=argv or [],
            env=env or {},
            cleanup=cleanup,
            run_key=run_key,
            cancel_check=cancel_check,
        )

    def execute_command(
        self,
        command: list[str],
        *,
        workdir: Path | None = None,
        workdir_files: dict[str, bytes] | None = None,
        env: dict[str, str] | None = None,
        cleanup: bool | None = None,
        run_key: str | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Run an argv list inside an ephemeral (or provided) workspace."""
        if not command:
            raise SandboxExecutionError("empty command")
        if self.capabilities.backend == IsolationBackend.MICROVM:
            raise SandboxExecutionError(
                "microVM backend selected but driver not implemented in this build"
            )
        return self._run_subprocess_command(
            command,
            workdir=workdir,
            workdir_files=workdir_files if workdir_files is not None else {},
            env=env or {},
            cleanup=cleanup,
            run_key=run_key,
            cancel_check=cancel_check,
        )

    def _prepare_workspace(
        self,
        workdir: Path | None,
        workdir_files: dict[str, bytes],
        *,
        cleanup: bool | None = None,
    ) -> tuple[Path, bool]:
        if workdir is not None:
            root = workdir
            owned = False if cleanup is None else cleanup
            root.mkdir(parents=True, exist_ok=True)
        else:
            root = Path(tempfile.mkdtemp(prefix="dm-sandbox-"))
            owned = True if cleanup is None else cleanup
        for rel, content in workdir_files.items():
            # Refuse absolute / traversal in seeded relative paths.
            rel_path = Path(rel)
            if rel_path.is_absolute() or ".." in rel_path.parts:
                raise SandboxExecutionError(f"unsafe workdir path refused: {rel}")
            path = root / rel_path
            for part in (path, *path.parents):
                if part == root:
                    break
                if part.is_symlink():
                    raise SandboxExecutionError("linked workdir path refused")
            if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
                raise SandboxExecutionError("non-regular workdir file refused")
            path.parent.mkdir(parents=True, exist_ok=True)
            if len(content) > self.limits.max_file_bytes:
                raise SandboxExecutionError(
                    f"seeded file exceeds max_file_bytes: {rel}"
                )
            path.write_bytes(content)
        return root, owned

    def _child_preexec(self) -> None:
        """Apply OS resource limits in the child before exec."""
        # CPU seconds (soft=hard).
        resource.setrlimit(resource.RLIMIT_CPU, (self.limits.cpu_seconds, self.limits.cpu_seconds))
        # Address-space / memory ceiling.
        resource.setrlimit(
            resource.RLIMIT_AS,
            (self.limits.memory_bytes, self.limits.memory_bytes),
        )
        # Cap number of processes where supported.
        if hasattr(resource, "RLIMIT_NPROC"):
            try:
                resource.setrlimit(
                    resource.RLIMIT_NPROC,
                    (self.limits.max_processes, self.limits.max_processes),
                )
            except (ValueError, OSError):
                pass
        # Drop to a safer umask; never raise privileges here.
        os.umask(0o077)

    def _sanitized_env(self, extra: dict[str, str]) -> dict[str, str]:
        # Minimal env — no host secrets, no Docker socket hints.
        base = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": "/tmp",
            "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
        }
        if self.limits.network_enabled:
            # Still avoid inheriting host credentials.
            for key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"):
                if key in os.environ:
                    base[key] = os.environ[key]
        else:
            # Explicitly clear proxy vars; kernel netns is not claimed.
            base["DM_NETWORK"] = "off"
        for key, value in extra.items():
            # Block obvious secret / docker mounts via env.
            upper = key.upper()
            if upper in {"DOCKER_HOST", "SSH_AUTH_SOCK", "AWS_SECRET_ACCESS_KEY", "OPENAI_API_KEY"}:
                continue
            if upper.startswith("DM_HOST_"):
                continue
            base[key] = value
        return base

    def _truncate(self, data: bytes) -> tuple[str, bool]:
        truncated = len(data) > self.limits.max_output_bytes
        chunk = data[: self.limits.max_output_bytes]
        return chunk.decode("utf-8", errors="replace"), truncated

    def _run_subprocess_python(
        self,
        source: str,
        *,
        workdir: Path | None = None,
        workdir_files: dict[str, bytes],
        argv: list[str],
        env: dict[str, str],
        cleanup: bool | None = None,
        run_key: str | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        files = {**workdir_files}
        # Keep a stable entry name for the runner (stripped from workspace listings).
        entry = f"_dm_entry_{uuid4().hex[:8]}.py"
        files[entry] = source.encode("utf-8")
        result = self._run_subprocess_command(
            ["/usr/bin/python3" if self.capabilities.backend == IsolationBackend.BUBBLEWRAP
             else os.environ.get("DM_SANDBOX_PYTHON", "python3"), entry, *argv],
            workdir=workdir,
            workdir_files=files,
            env=env,
            cleanup=cleanup,
            run_key=run_key,
            cancel_check=cancel_check,
        )
        # Best-effort cleanup of the ephemeral entry when the workspace is kept.
        if workdir is not None and cleanup is False:
            try:
                (Path(workdir) / entry).unlink(missing_ok=True)
            except OSError:
                pass
        return result

    def _run_subprocess_command(
        self,
        command: list[str],
        *,
        workdir: Path | None = None,
        workdir_files: dict[str, bytes],
        env: dict[str, str],
        cleanup: bool | None = None,
        run_key: str | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        if resource is None or os.name != "posix":
            raise SandboxExecutionError("No qualified native sandbox on this OS; execution refused")
        if self.capabilities.backend == IsolationBackend.BUBBLEWRAP:
            from double_miroir.sandboxd.linux import run_isolated, LinuxSandboxError
            if not self.capabilities.driver_ready:
                raise SandboxExecutionError("Bubblewrap namespace probe failed; no fallback")
            if env:
                raise SandboxExecutionError("arbitrary guest environment refused")
            if self.limits.network_enabled:
                raise SandboxExecutionError("isolated backend never enables network")
            root, owned = self._prepare_workspace(workdir, workdir_files, cleanup=cleanup)
            key = str(run_key or uuid4())
            def started(proc):
                with self._active_lock:
                    self._active[key] = proc
            try:
                result = run_isolated(self.capabilities.executable, root, command,
                                      self.limits, cancel_check=cancel_check, on_start=started)
                return {**result, "workdir": str(root), "isolation": self.capabilities.as_public(),
                        "limits": self.limits.model_dump()}
            except (OSError, LinuxSandboxError, subprocess.SubprocessError) as exc:
                return {"ok": False, "error": str(exc), "stdout": "", "stderr": str(exc),
                        "isolation": self.capabilities.as_public(), "untrusted": True}
            finally:
                with self._active_lock:
                    self._active.pop(key, None)
                if owned:
                    shutil.rmtree(root, ignore_errors=True)
        root, owned = self._prepare_workspace(workdir, workdir_files, cleanup=cleanup)
        # Refuse to expose a Docker socket even if the host has one.
        docker_sock = Path("/var/run/docker.sock")
        key = str(run_key or uuid4())
        proc: subprocess.Popen[bytes] | None = None
        try:
            proc = subprocess.Popen(
                command,
                cwd=root,
                env=self._sanitized_env(env),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                preexec_fn=self._child_preexec,
                start_new_session=True,
            )
            with self._active_lock:
                self._active[key] = proc
            deadline = time.monotonic() + float(self.limits.wall_seconds)
            cancelled = False
            while True:
                if cancel_check and cancel_check():
                    cancelled = True
                    self.cancel_run(key)
                    break
                if proc.poll() is not None:
                    break
                if time.monotonic() >= deadline:
                    self.cancel_run(key)
                    stdout_b, stderr_b = proc.communicate(timeout=2.0)
                    stdout, stdout_trunc = self._truncate(stdout_b or b"")
                    stderr, stderr_trunc = self._truncate(stderr_b or b"")
                    return {
                        "ok": False,
                        "exit_code": None,
                        "stdout": stdout,
                        "stderr": stderr or "wall-clock timeout",
                        "stdout_truncated": stdout_trunc,
                        "stderr_truncated": stderr_trunc,
                        "timed_out": True,
                        "cancelled": False,
                        "workdir": str(root),
                        "isolation": self.capabilities.as_public(),
                        "limits": self.limits.model_dump(),
                        "network_enabled": self.limits.network_enabled,
                        "docker_socket_mounted": False,
                        "untrusted": True,
                    }
                time.sleep(0.05)
            stdout_b, stderr_b = proc.communicate(timeout=2.0)
            stdout, stdout_trunc = self._truncate(stdout_b or b"")
            stderr, stderr_trunc = self._truncate(stderr_b or b"")
            if cancelled:
                return {
                    "ok": False,
                    "exit_code": proc.returncode,
                    "stdout": stdout,
                    "stderr": stderr or "cancelled",
                    "stdout_truncated": stdout_trunc,
                    "stderr_truncated": stderr_trunc,
                    "timed_out": False,
                    "cancelled": True,
                    "workdir": str(root),
                    "isolation": self.capabilities.as_public(),
                    "limits": self.limits.model_dump(),
                    "network_enabled": self.limits.network_enabled,
                    "docker_socket_present_on_host": docker_sock.exists(),
                    "docker_socket_mounted": False,
                    "untrusted": True,
                }
            result: dict[str, Any] = {
                "ok": proc.returncode == 0,
                "exit_code": proc.returncode,
                "stdout": stdout,
                "stderr": stderr,
                "stdout_truncated": stdout_trunc,
                "stderr_truncated": stderr_trunc,
                "timed_out": False,
                "cancelled": False,
                "workdir": str(root),
                "isolation": self.capabilities.as_public(),
                "limits": self.limits.model_dump(),
                "network_enabled": self.limits.network_enabled,
                "docker_socket_present_on_host": docker_sock.exists(),
                "docker_socket_mounted": False,
                "untrusted": True,
            }
            return result
        finally:
            with self._active_lock:
                self._active.pop(key, None)
            if owned:
                shutil.rmtree(root, ignore_errors=True)
