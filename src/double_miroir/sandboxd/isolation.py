"""Isolation backends for sandboxd.

True microVM / hypervisor isolation is preferred for untrusted code (Tome §6).
In CI and local smoke runs that capability is usually unavailable; we fall back
to a reinforced subprocess backend and surface the limitation explicitly.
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
    network_isolation: str  # "off" | "proxy_allowlist" | "host_shared"
    filesystem: str  # "ephemeral_tmpdir" | "microvm_rootfs"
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
        network_isolation="off",
        filesystem="ephemeral_tmpdir",
        notes=[
            "microVM unavailable — using reinforced subprocess isolation.",
            "Limits: RLIMIT_CPU / RLIMIT_AS / wall timeout / ephemeral FS / "
            "no Docker socket / network disabled by policy (not a kernel netns).",
            "Do not treat this backend as a hard security boundary for "
            "hostile multi-tenant workloads.",
        ],
    )
