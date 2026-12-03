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
    REINFORCED_SUBPROCESS = "reinforced_subprocess"


class IsolationCapabilities(BaseModel):
    backend: IsolationBackend
    microvm_available: bool = False
    network_isolation: str  # "off" | "proxy_allowlist" | "host_shared" | "unproven"
    filesystem: str  # "ephemeral_tmpdir" | "microvm_rootfs" | "path_scoped_userspace"
    notes: list[str] = Field(default_factory=list)

    def as_public(self) -> dict[str, Any]:
        return self.model_dump()


def detect_isolation() -> IsolationCapabilities:
    """Pick the strongest realistic backend for this host."""
    # Placeholder probe: a real deploy would look for Firecracker / Cloud
    # Hypervisor / Kata. None of those are assumed present in CI.
    microvm_bin = shutil.which("firecracker") or os.environ.get("DM_MICROVM_BIN")
    if microvm_bin and os.path.exists(str(microvm_bin)):
        return IsolationCapabilities(
            backend=IsolationBackend.MICROVM,
            microvm_available=True,
            network_isolation="off",
            filesystem="microvm_rootfs",
            notes=["microVM binary detected; hypervisor path selected."],
        )

    return IsolationCapabilities(
        backend=IsolationBackend.REINFORCED_SUBPROCESS,
        microvm_available=False,
        # Honest: policy disables sockets; not a kernel netns / OS confinement proof.
        network_isolation="unproven",
        filesystem="path_scoped_userspace",
        notes=[
            "microVM unavailable — reinforced subprocess only.",
            "Limits: RLIMIT_CPU / RLIMIT_AS / wall timeout / ephemeral FS / "
            "no Docker socket / network disabled by policy (not a kernel netns).",
            "Do not treat this backend as OS-level confinement or a hard "
            "security boundary for hostile multi-tenant workloads.",
            "Generated-code execution stays unavailable until a proven OS backend "
            "is present; demos must opt in explicitly.",
        ],
    )


def generated_code_execution_status(
    caps: IsolationCapabilities | None = None,
) -> dict[str, Any]:
    """Exact status for agentic generated-code execution.

    Reinforced subprocess alone does **not** unlock the normal path.
    """
    c = caps or detect_isolation()
    if c.backend == IsolationBackend.MICROVM and c.microvm_available:
        return {
            "status": "available",
            "backend": c.backend.value,
            "demo_limited": False,
            "detail": "microVM backend proven for generated-code isolation.",
        }
    return {
        "status": "unavailable",
        "backend": c.backend.value,
        "demo_limited": True,
        "detail": (
            "OS isolation backend not proven — generated-code execution "
            "unavailable on the normal path. Reinforced subprocess may be used "
            "only as an explicitly labelled demo."
        ),
    }


def demo_exec_allowed() -> bool:
    """Explicit demo opt-in (env). Never implied by reinforced_subprocess alone."""
    return (os.environ.get("DM_EXEC_DEMO") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
