"""Opt-in Bubblewrap execution on Linux.

The host binds a disposable copy of the workspace, never the application's
data directory. The kernel supplies mount, network, PID and user namespaces.
Only validated regular files are copied back. This is not a microVM or a
complete hostile multi-tenant resource isolation boundary.
"""
from __future__ import annotations

import json
import os
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from double_miroir.sandboxd.limits import ResourceLimits


class LinuxSandboxError(RuntimeError):
    pass


def _runtime_mounts() -> list[str]:
    args: list[str] = []
    # Mount only OS-supplied runtime directories, not /usr/local, /etc,
    # /home, /root, /run, /var or the application checkout.
    for name in ("/usr/bin", "/usr/lib", "/usr/lib64", "/usr/share",
                 "/bin", "/lib", "/lib64"):
        path = Path(name)
        if path.is_symlink():
            args += ["--symlink", os.readlink(path), name]
        elif path.is_dir():
            args += ["--ro-bind", name, name]
    return args


def bubblewrap_argv(binary: str, root: Path, command: list[str],
                    limits: ResourceLimits) -> list[str]:
    if limits.network_enabled:
        raise LinuxSandboxError("isolated backend never enables network")
    if not command:
        raise LinuxSandboxError("empty command")
    return [binary, "--unshare-all", "--die-with-parent", "--new-session",
            "--cap-drop", "ALL", "--clearenv",
            "--setenv", "PATH", "/usr/bin:/bin",
            "--setenv", "HOME", "/tmp",
            "--setenv", "LANG", "C.UTF-8",
            "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
            "--setenv", "PYTHONNOUSERSITE", "1",
            "--dir", "/usr", *_runtime_mounts(),
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
            "--bind", str(root.resolve()), "/work", "--chdir", "/work",
            "--remount-ro", "/",
            "--", "/usr/bin/prlimit",
            f"--cpu={limits.cpu_seconds}:{limits.cpu_seconds}",
            f"--as={limits.memory_bytes}:{limits.memory_bytes}",
            f"--nproc={limits.max_processes}:{limits.max_processes}",
            f"--fsize={limits.max_file_bytes}:{limits.max_file_bytes}",
            "--nofile=128:128", "--core=0:0", "--", *command]


@lru_cache(maxsize=4)
def probe_bubblewrap(binary: str) -> tuple[bool, str]:
    """Run a real guest witness; binary presence alone is insufficient."""
    if sys.platform != "linux" or not binary or not os.path.isabs(binary):
        return False, "Linux/Bubblewrap unavailable"
    try:
        with tempfile.TemporaryDirectory(prefix="dm-probe-") as tmp:
            host = Path(tmp)
            marker = host / "host-secret"
            marker.write_text("private", encoding="utf-8")
            root = host / "guest"
            root.mkdir()
            ns = {n: os.readlink(f"/proc/self/ns/{n}") for n in ("net", "mnt", "pid", "user")}
            script = (
                "import os,json,pathlib; "
                "p=pathlib.Path('witness'); p.write_text('guest'); "
                "print(json.dumps({'ns':{n:os.readlink('/proc/self/ns/'+n) "
                "for n in ('net','mnt','pid','user')},"
                f"'host_visible':os.path.exists({str(marker)!r}),"
                "'secret_env':os.getenv('DM_PROBE_SECRET'),"
                "'docker':os.path.exists('/var/run/docker.sock')}))"
            )
            result = subprocess.run(
                bubblewrap_argv(binary, root, ["/usr/bin/python3", "-c", script],
                                ResourceLimits()),
                stdin=subprocess.DEVNULL, capture_output=True, timeout=8,
                env={"PATH": "/usr/bin:/bin", "DM_PROBE_SECRET": "not-for-guest"},
                check=False,
            )
            if result.returncode:
                return False, "namespace probe failed: " + result.stderr.decode(errors="replace")[:300]
            witness = json.loads(result.stdout)
            if (any(witness["ns"][n] == ns[n] for n in ns) or witness["host_visible"]
                    or witness["secret_env"] is not None or witness["docker"]
                    or (root / "witness").read_text() != "guest"):
                return False, "namespace probe did not establish required isolation"
            return True, "mount/net/PID/user namespace and workspace witness passed"
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        return False, f"namespace probe failed: {type(exc).__name__}"


def regular_files(root: Path, limits: ResourceLimits) -> dict[str, Path]:
    """Never follow guest symlinks, hardlinks, sockets, FIFOs or device nodes."""
    result: dict[str, Path] = {}
    total = 0
    count = 0
    for parent, dirs, names in os.walk(root, followlinks=False):
        for name in dirs + names:
            path = Path(parent) / name
            info = path.lstat()
            count += 1
            if count > limits.max_workspace_entries:
                raise LinuxSandboxError("workspace entry limit exceeded")
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise LinuxSandboxError("workspace contains non-regular or linked file")
            total += info.st_size
            if info.st_size > limits.max_file_bytes or total > limits.max_workspace_bytes:
                raise LinuxSandboxError("workspace byte limit exceeded")
            result[path.relative_to(root).as_posix()] = path
    return result


def _kill(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        proc.kill()


def run_isolated(binary: str, root: Path, command: list[str], limits: ResourceLimits,
                 *, cancel_check: Callable[[], bool] | None = None,
                 on_start: Callable[[subprocess.Popen], None] | None = None) -> dict[str, Any]:
    """Execute in a disposable staged copy; bound output while draining pipes."""
    if limits.network_enabled:
        raise LinuxSandboxError("isolated backend never enables network")
    with tempfile.TemporaryDirectory(prefix="dm-isolated-") as tmp:
        staged = Path(tmp) / "work"
        staged.mkdir(mode=0o700)
        original = regular_files(root, limits)
        for rel, path in original.items():
            dest = staged / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
        argv = bubblewrap_argv(binary, staged, command, limits)
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env={"PATH": "/usr/bin:/bin"},
                                start_new_session=True, close_fds=True)
        buffers = {"stdout": bytearray(), "stderr": bytearray()}
        truncated = {"stdout": False, "stderr": False}
        deadline = time.monotonic() + limits.wall_seconds
        cancelled = timed_out = False
        failure = ""
        try:
            if on_start:
                on_start(proc)
            with selectors.DefaultSelector() as selector:
                for name in buffers:
                    pipe = getattr(proc, name)
                    os.set_blocking(pipe.fileno(), False)
                    selector.register(pipe, selectors.EVENT_READ, name)
                while selector.get_map() or proc.poll() is None:
                    if cancel_check and cancel_check():
                        cancelled = True
                        break
                    if time.monotonic() >= deadline:
                        timed_out = True
                        break
                    for key, _ in selector.select(timeout=0.05):
                        try:
                            chunk = os.read(key.fd, 65536)
                        except BlockingIOError:
                            continue
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        name = key.data
                        room = max(0, limits.max_output_bytes - len(buffers[name]))
                        buffers[name].extend(chunk[:room])
                        truncated[name] |= len(chunk) > room
                    # A monitored aggregate cap, not a filesystem quota.
                    try:
                        regular_files(staged, limits)
                    except (LinuxSandboxError, OSError) as exc:
                        # During a rename a path can disappear. Retry next tick;
                        # stable invalid trees are refused at publication.
                        if isinstance(exc, LinuxSandboxError):
                            failure = str(exc)
                            break
            if cancelled or timed_out or failure:
                _kill(proc)
            proc.wait(timeout=3)
        finally:
            if proc.poll() is None:
                _kill(proc)
                proc.wait(timeout=3)
            for name in buffers:
                getattr(proc, name).close()
        # The PID namespace is gone. Inspect output before reading any bytes.
        # Fail closed and leave the prior workspace unchanged on invalid output.
        if not (cancelled or timed_out or failure) and proc.returncode == 0:
            try:
                final = regular_files(staged, limits)
                # Preflight destination conflicts before modifying any file.
                for rel in final:
                    dest = root / rel
                    if dest.is_dir() or any(parent.is_file() for parent in dest.parents if parent != root and root in parent.parents):
                        raise LinuxSandboxError("file/directory type change refused")
                for rel, path in final.items():
                    dest = root / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    # Destination tree is host-owned and unchanged by the guest.
                    fd, temp = tempfile.mkstemp(prefix="_dm_copy_", dir=dest.parent)
                    try:
                        with os.fdopen(fd, "wb") as stream, path.open("rb") as source:
                            shutil.copyfileobj(source, stream)
                        os.replace(temp, dest)
                    finally:
                        Path(temp).unlink(missing_ok=True)
                for rel in original.keys() - final.keys():
                    (root / rel).unlink(missing_ok=True)
            except (OSError, LinuxSandboxError) as exc:
                failure = str(exc)
        stderr = buffers["stderr"].decode("utf-8", errors="replace")
        if failure or timed_out or cancelled:
            stderr += ("\n" if stderr else "") + (failure or ("cancelled" if cancelled else "wall-clock timeout"))
        return {"ok": proc.returncode == 0 and not (cancelled or timed_out or failure),
                "exit_code": proc.returncode, "stdout": buffers["stdout"].decode("utf-8", errors="replace"),
                "stderr": stderr, "stdout_truncated": truncated["stdout"],
                "stderr_truncated": truncated["stderr"], "timed_out": timed_out,
                "cancelled": cancelled, "error": failure or None,
                "network_enabled": False, "docker_socket_mounted": False,
                "untrusted": True}
