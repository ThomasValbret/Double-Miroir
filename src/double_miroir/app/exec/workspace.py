"""Confined run workspace: read/write/modify + declared host commands."""

from __future__ import annotations

import hashlib
import mimetypes
import shutil
import stat
import zipfile
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
import os
from typing import Any
from uuid import UUID, uuid4

from double_miroir.sandboxd.executor import SandboxExecutor
from double_miroir.sandboxd.isolation import (
    detect_isolation,
    generated_code_execution_status,
    IsolationBackend,
    IsolationCapabilities,
)
from double_miroir.sandboxd.limits import DEFAULT_LIMITS, ResourceLimits


class WorkspaceExecError(RuntimeError):
    """Path confinement or policy violation inside a run workspace."""


# Declared host commands only (basename → argv prefix). No shell.
ALLOWED_HOST_COMMANDS: dict[str, list[str]] = {
    "python3": ["python3"],
    "python": ["python3"],
    "ls": ["ls"],
    "wc": ["wc"],
    "sort": ["sort"],
    "head": ["head"],
    "tail": ["tail"],
    "cat": ["cat"],
    "zip": ["zip"],
    "unzip": ["unzip"],
    "sha256sum": ["sha256sum"],
}


def isolation_guarantees(*, limits: ResourceLimits | None = None,
                         capabilities: IsolationCapabilities | None = None) -> dict[str, Any]:
    """Announce real isolation guarantees (not aspirational / not false confined)."""
    caps = capabilities or detect_isolation()
    lim = limits or DEFAULT_LIMITS
    gen = generated_code_execution_status(caps)
    # Reinforced subprocess: do not publish "closed_by_default" / "confined_*"
    # as proven OS guarantees — path scoping is userspace only.
    if caps.microvm_available:
        network = "closed_by_default"
        filesystem = "microvm_rootfs"
    elif caps.backend == IsolationBackend.BUBBLEWRAP and caps.driver_ready:
        network = "kernel_network_namespace"
        filesystem = "linux_mount_namespace"
    else:
        network = "policy_disabled_not_netns"
        filesystem = "path_scoped_userspace"
    return {
        "ok": True,
        "backend": caps.backend.value,
        "microvm_available": caps.microvm_available,
        "network": network,
        "network_enabled": lim.network_enabled,
        "secrets_in_scope": False,
        "secrets_note": "Host secrets and API keys are scrubbed from the guest env.",
        "limits": {
            "wall_seconds": lim.wall_seconds,
            "cpu_seconds": lim.cpu_seconds,
            "memory_bytes": lim.memory_bytes,
            "max_processes": lim.max_processes,
            "max_output_bytes": lim.max_output_bytes,
            "max_file_bytes": getattr(lim, "max_file_bytes", 2 * 1024 * 1024),
        },
        "filesystem": filesystem,
        "generated_code_execution": gen["status"],
        "generated_code": gen,
        "notes": list(caps.notes)
        + [
            "Path traversal outside the run workspace is refused (userspace check).",
            "Bubblewrap uses a private network namespace when its probe succeeds; "
            "reinforced subprocess only has policy-level network restrictions.",
            "Neither subprocess nor Bubblewrap is a microVM or a hard multi-tenant resource boundary.",
            (
                "Generated-code status: "
                + str(gen.get("status"))
                + " — "
                + str(gen.get("detail") or "")
            ),
        ],
        "isolation": caps.as_public(),
    }


class RunWorkspace:
    """Per-run directory with path confinement and durable file listing."""

    def __init__(
        self,
        *,
        root: Path,
        profile_id: UUID,
        run_id: UUID | None = None,
        project_id: UUID | None = None,
        limits: ResourceLimits | None = None,
        max_file_bytes: int = 2 * 1024 * 1024,
        max_executions: int = 8,
        capabilities: IsolationCapabilities | None = None,
    ) -> None:
        self.profile_id = profile_id
        self.run_id = run_id or uuid4()
        self.project_id = project_id
        base = limits or DEFAULT_LIMITS
        self.limits = base.model_copy(update={"max_file_bytes": max_file_bytes})
        self.max_file_bytes = max_file_bytes
        self.max_executions = max_executions
        self.exec_count = 0
        self.root = Path(root) / str(profile_id) / str(self.run_id)
        self.root.mkdir(parents=True, exist_ok=True)
        self._executor = SandboxExecutor(limits=self.limits, capabilities=capabilities)
        self._cancel_requested = False

    def cancel_active(self) -> bool:
        """Signal cancellation and kill the active sandbox process for this run."""
        self._cancel_requested = True
        return self._executor.cancel_run(str(self.run_id))

    def resolve(self, rel: str) -> Path:
        """Resolve a relative path; refuse absolute / traversal."""
        raw = (rel or "").strip()
        # Reject Windows drive/UNC/ADS/device spellings on every platform.
        win = PureWindowsPath(raw)
        if (not raw or raw.startswith(("/", "\\", "~")) or win.drive
                or any(":" in p or PureWindowsPath(p).is_reserved() for p in win.parts)
                or ".." in win.parts):
            raise WorkspaceExecError("absolute or empty path refused")
        # Normalize separators; reject parent segments.
        parts = Path(raw).parts
        if any(p in {"..", ""} for p in parts):
            raise WorkspaceExecError("path traversal refused")
        raw_path = self.root / Path(*parts)
        for part in (raw_path, *raw_path.parents):
            if part == self.root:
                break
            if part.is_symlink() or part.is_junction():
                raise WorkspaceExecError("symlink/junction refused")
        if raw_path.exists() and not raw_path.is_dir():
            info = raw_path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise WorkspaceExecError("non-regular or linked file refused")
        candidate = raw_path.resolve()
        root_resolved = self.root.resolve()
        try:
            candidate.relative_to(root_resolved)
        except ValueError as exc:
            raise WorkspaceExecError("path outside workspace refused") from exc
        return candidate

    def write(self, rel: str, content: bytes | str, *, overwrite: bool = True) -> dict[str, Any]:
        data = content.encode("utf-8") if isinstance(content, str) else content
        if len(data) > self.max_file_bytes:
            raise WorkspaceExecError(
                f"file exceeds max_file_bytes ({self.max_file_bytes})"
            )
        path = self.resolve(rel)
        if path.exists() and not overwrite:
            raise WorkspaceExecError("file exists and overwrite=false")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return self._file_meta(rel, path)

    def read(self, rel: str, *, max_bytes: int | None = None) -> dict[str, Any]:
        path = self.resolve(rel)
        if not path.is_file():
            raise WorkspaceExecError(f"missing file: {rel}")
        cap = max_bytes or self.max_file_bytes
        cap = min(max(1, cap), self.max_file_bytes)
        with path.open("rb") as stream:
            chunk = stream.read(cap)
        truncated = path.stat().st_size > len(chunk)
        meta = self._file_meta(rel, path)
        try:
            text = chunk.decode("utf-8")
            meta["text"] = text
            meta["encoding"] = "utf-8"
        except UnicodeDecodeError:
            meta["text"] = None
            meta["encoding"] = "binary"
            meta["hex_head"] = chunk[:64].hex()
        meta["truncated"] = truncated
        meta["ok"] = True
        return meta

    def modify(
        self,
        rel: str,
        *,
        find: str,
        replace: str,
        count: int = 0,
    ) -> dict[str, Any]:
        path = self.resolve(rel)
        if not path.is_file():
            raise WorkspaceExecError(f"missing file: {rel}")
        if path.stat().st_size > self.max_file_bytes:
            raise WorkspaceExecError("file exceeds max_file_bytes")
        text = path.read_text(encoding="utf-8")
        if count and count > 0:
            updated = text.replace(find, replace, count)
        else:
            updated = text.replace(find, replace)
        if len(updated.encode("utf-8")) > self.max_file_bytes:
            raise WorkspaceExecError("modified file exceeds max_file_bytes")
        path.write_text(updated, encoding="utf-8")
        meta = self._file_meta(rel, path)
        meta["ok"] = True
        meta["replacements"] = text.count(find) if count == 0 else min(count, text.count(find))
        return meta

    def list_files(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.root.exists():
            return out
        for parent, dirs, names in os.walk(self.root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not (Path(parent)/d).is_symlink()
                             and not (Path(parent)/d).is_junction())
            for name in sorted(names):
                path = Path(parent)/name
                if path.is_symlink() or path.is_junction() or not path.is_file():
                    continue
                if path.stat().st_nlink != 1 or path.stat().st_size > self.max_file_bytes:
                    continue
                rel = path.relative_to(self.root).as_posix()
                if Path(rel).name.startswith("_dm_"):
                    continue
                out.append(self._file_meta(rel, path))
        out.sort(key=lambda m: m["path"])
        return out

    def snapshot_files(self) -> dict[str, bytes]:
        return {
            meta["path"]: self.resolve(meta["path"]).read_bytes()
            for meta in self.list_files()
        }

    def run_python(
        self,
        source: str,
        *,
        network_enabled: bool = False,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        self._budget_tick()
        before = {m["path"]: m["digest"] for m in self.list_files()}
        limits = self.limits.model_copy(update={"network_enabled": bool(network_enabled)})
        if network_enabled and not self.limits.network_enabled:
            raise WorkspaceExecError("network remains disabled by sandbox policy")
        self._executor = SandboxExecutor(limits=limits, capabilities=self._executor.capabilities)
        def _cancel() -> bool:
            if self._cancel_requested:
                return True
            return bool(cancel_check and cancel_check())

        result = self._executor.execute_python(
            source,
            workdir=self.root,
            workdir_files=None,
            cleanup=False,
            run_key=str(self.run_id),
            cancel_check=_cancel,
        )
        after = self.list_files()
        produced = [
            m for m in after if m["path"] not in before or m["digest"] != before.get(m["path"])
        ]
        result["files"] = after
        result["files_changed"] = produced
        result["workspace"] = str(self.root)
        result["run_id"] = str(self.run_id)
        result["exec_count"] = self.exec_count
        result["guarantees"] = isolation_guarantees(limits=limits, capabilities=self._executor.capabilities)
        return result

    def run_host_command(
        self,
        command: str,
        *,
        argv: list[str] | None = None,
        network_enabled: bool = False,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        self._budget_tick()
        name = Path(command).name
        if name not in ALLOWED_HOST_COMMANDS:
            raise WorkspaceExecError(
                f"host command '{name}' not in declared allowlist "
                f"({', '.join(sorted(ALLOWED_HOST_COMMANDS))})"
            )
        base = list(ALLOWED_HOST_COMMANDS[name])
        extra = list(argv or [])
        # Refuse shell metacharacters in argv pieces.
        for piece in extra:
            if any(c in piece for c in (";", "|", "&", "`", "$", "\n", "\r")):
                raise WorkspaceExecError("shell metacharacters refused in argv")
            if piece.startswith("-") and name in {"cat", "head", "tail", "ls"}:
                # Allow common flags; still confined by cwd.
                pass
            elif ".." in piece or piece.startswith("/"):
                # Relative workspace paths only (except flags).
                if not piece.startswith("-"):
                    # Validate as workspace-relative when it looks like a path.
                    if "/" in piece or "." in piece:
                        self.resolve(piece.lstrip("./"))
        full = base + extra
        before = {m["path"]: m["digest"] for m in self.list_files()}
        limits = self.limits.model_copy(update={"network_enabled": bool(network_enabled)})
        if network_enabled and not self.limits.network_enabled:
            raise WorkspaceExecError("network remains disabled by sandbox policy")
        self._executor = SandboxExecutor(limits=limits, capabilities=self._executor.capabilities)

        def _cancel() -> bool:
            if self._cancel_requested:
                return True
            return bool(cancel_check and cancel_check())

        result = self._executor.execute_command(
            full,
            workdir=self.root,
            cleanup=False,
            run_key=str(self.run_id),
            cancel_check=_cancel,
        )
        after = self.list_files()
        produced = [
            m for m in after if m["path"] not in before or m["digest"] != before.get(m["path"])
        ]
        result["files"] = after
        result["files_changed"] = produced
        result["command"] = full
        result["workspace"] = str(self.root)
        result["run_id"] = str(self.run_id)
        result["exec_count"] = self.exec_count
        result["guarantees"] = isolation_guarantees(limits=limits, capabilities=self._executor.capabilities)
        return result

    def make_archive(self, rel_out: str = "out.zip", *, include: list[str] | None = None) -> dict[str, Any]:
        out_path = self.resolve(rel_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for meta in self.list_files():
                if include is not None and meta["path"] not in include:
                    continue
                if meta["path"] == rel_out:
                    continue
                zf.write(self.resolve(meta["path"]), arcname=meta["path"])
        return self._file_meta(rel_out, out_path)

    def clear(self) -> None:
        if self.root.exists():
            shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, exist_ok=True)
        self.exec_count = 0

    def _budget_tick(self) -> None:
        if self.exec_count >= self.max_executions:
            raise WorkspaceExecError(
                f"execution budget exhausted ({self.max_executions})"
            )
        self.exec_count += 1

    def _file_meta(self, rel: str, path: Path) -> dict[str, Any]:
        if path.is_file() and path.stat().st_size > self.max_file_bytes:
            raise WorkspaceExecError("file exceeds max_file_bytes")
        data = path.read_bytes() if path.is_file() else b""
        mime, _ = mimetypes.guess_type(rel)
        return {
            "path": rel.replace("\\", "/"),
            "byte_size": len(data),
            "digest": hashlib.sha256(data).hexdigest() if data else "",
            "mime": mime or "application/octet-stream",
            "name": Path(rel).name,
        }
