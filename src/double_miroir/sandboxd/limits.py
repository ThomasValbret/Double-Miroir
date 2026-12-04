"""Resource limits for sandboxed execution."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ResourceLimits(BaseModel):
    """Hard caps applied around untrusted code."""

    cpu_seconds: int = Field(default=5, ge=1, le=300)
    memory_bytes: int = Field(default=256 * 1024 * 1024, ge=16 * 1024 * 1024)
    wall_seconds: float = Field(default=10.0, gt=0, le=600)
    max_output_bytes: int = Field(default=64 * 1024, ge=1024)
    max_processes: int = Field(default=32, ge=1)
    max_file_bytes: int = Field(default=2 * 1024 * 1024, ge=1024)
    max_workspace_bytes: int = Field(default=32 * 1024 * 1024, ge=1024)
    max_workspace_entries: int = Field(default=512, ge=1)
    network_enabled: bool = False


DEFAULT_LIMITS = ResourceLimits()
