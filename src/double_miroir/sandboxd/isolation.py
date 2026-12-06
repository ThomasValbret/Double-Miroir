"""Isolation backends for sandboxd.

True microVM / hypervisor isolation is preferred for untrusted code (Tome §6).
In CI and local smoke runs that capability is usually unavailable; we fall back
to a reinforced subprocess backend and surface the limitation explicitly —
never as proven OS confinement.
"""

from __future__ import annotations

import os
import shutil
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class IsolationBackend(StrEnum):
    MICROVM = "microvm"
    BUBBLEWRAP = "bubblewrap"
    REINFORCED_SUBPROCESS = "reinforced_subprocess"


class IsolationCapabilities(BaseModel):
    backend: IsolationBackend
    microvm_available: bool = False
    driver_ready: bool = False
    executable: str = ""
    network_isolation: str  # "off" | "proxy_allowlist" | "host_shared" | "unproven"
    filesystem: str  # "ephemeral_tmpdir" | "microvm_rootfs" | "path_scoped_userspace"
    notes: list[str] = Field(default_factory=list)

    def as_public(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def microvm_driver_ready() -> bool:
    """True only when a real microVM driver is wired in sandboxd.

    Detecting a Firecracker binary is not enough — ``SandboxExecutor`` still
    raises until a driver lands. Never advertise ``available`` without this.
    """
    return False


def detect_isolation() -> IsolationCapabilities:
    """Pick the strongest realistic backend for this host."""
    if os.name == "nt":
        return IsolationCapabilities(
            backend=IsolationBackend.REINFORCED_SUBPROCESS,
            network_isolation="unproven", filesystem="unavailable",
            notes=["Windows native server supported; generated code and subprocess demo refused until a qualified Windows isolation driver exists."],
        )
    if os.environ.get("DM_EXEC_BACKEND", "").strip().lower() == "bubblewrap":
        from double_miroir.sandboxd.linux import probe_bubblewrap
        binary = shutil.which("bwrap") or ""
        ready, detail = probe_bubblewrap(binary)
        return IsolationCapabilities(
            backend=IsolationBackend.BUBBLEWRAP, executable=binary, driver_ready=ready,
            network_isolation="off" if ready else "unproven",
            filesystem="linux_mount_namespace" if ready else "unavailable",
            notes=[detail, "No automatic fallback; not a microVM or a multi-tenant hard boundary."],
        )
    # Placeholder probe: a real deploy would look for Firecracker / Cloud
    # Hypervisor / Kata. None of those are assumed present in CI.
    microvm_bin = shutil.which("firecracker") or os.environ.get("DM_MICROVM_BIN")
    bin_present = bool(microvm_bin and os.path.exists(str(microvm_bin)))
    if bin_present and microvm_driver_ready():
        return IsolationCapabilities(
            backend=IsolationBackend.MICROVM,
            microvm_available=True,
            network_isolation="off",
            filesystem="microvm_rootfs",
            notes=["microVM binary + driver ready; hypervisor path selected."],
        )

    notes = [
        "microVM unavailable — reinforced subprocess only.",
        "Limits: RLIMIT_CPU / RLIMIT_AS / wall timeout / ephemeral FS / "
        "no Docker socket / network disabled by policy (not a kernel netns).",
        "Do not treat this backend as OS-level confinement or a hard "
        "security boundary for hostile multi-tenant workloads.",
        "Generated-code execution stays unavailable until a proven OS backend "
        "is present; demos must opt in explicitly.",
    ]
    if bin_present:
        notes.insert(
            0,
            "microVM binary detected but driver not implemented — "
            "not advertising available (detect≠driver).",
        )
    return IsolationCapabilities(
        backend=IsolationBackend.REINFORCED_SUBPROCESS,
        microvm_available=False,
        # Honest: policy disables sockets; not a kernel netns / OS confinement proof.
        network_isolation="unproven",
        filesystem="path_scoped_userspace",
        notes=notes,
    )


def generated_code_execution_status(
    caps: IsolationCapabilities | None = None,
) -> dict[str, Any]:
    """Exact status for agentic generated-code execution.

    Reinforced subprocess alone does **not** unlock the normal path.
    Binary detection without a driver stays ``unavailable``.
    """
    c = caps or detect_isolation()
    if c.backend == IsolationBackend.BUBBLEWRAP:
        return {"status": "available" if c.driver_ready else "unavailable",
                "backend": c.backend.value, "demo_limited": False,
                "detail": "; ".join(c.notes), "driver_ready": c.driver_ready}
    if (
        c.backend == IsolationBackend.MICROVM
        and c.microvm_available
        and microvm_driver_ready()
    ):
        return {
            "status": "available",
            "backend": c.backend.value,
            "demo_limited": False,
            "detail": "microVM backend proven for generated-code isolation.",
        }
    detail = (
        "OS isolation backend not proven — generated-code execution "
        "unavailable on the normal path. Reinforced subprocess may be used "
        "only as an explicitly labelled demo."
    )
    if not microvm_driver_ready() and (
        shutil.which("firecracker") or os.environ.get("DM_MICROVM_BIN")
    ):
        detail = (
            "microVM binary may be present but driver is not implemented — "
            "generated-code execution unavailable (detect≠driver)."
        )
    return {
        "status": "unavailable",
        "backend": c.backend.value,
        "demo_limited": True,
        "detail": detail,
        "microvm_driver_ready": False,
    }


def demo_exec_allowed() -> bool:
    """Explicit demo opt-in (env). Never implied by reinforced_subprocess alone."""
    return os.name == "posix" and (os.environ.get("DM_EXEC_DEMO") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
