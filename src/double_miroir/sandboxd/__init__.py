"""sandboxd — environment supervision and sandboxed execution."""

from double_miroir.sandboxd.executor import SandboxExecutionError, SandboxExecutor
from double_miroir.sandboxd.isolation import IsolationBackend, IsolationCapabilities, detect_isolation
from double_miroir.sandboxd.limits import DEFAULT_LIMITS, ResourceLimits
from double_miroir.sandboxd.recipes import EnvironmentRecipe, RecipeCatalog
from double_miroir.sandboxd.supervisor import SandboxSupervisor

__all__ = [
    "DEFAULT_LIMITS",
    "EnvironmentRecipe",
    "IsolationBackend",
    "IsolationCapabilities",
    "RecipeCatalog",
    "ResourceLimits",
    "SandboxExecutionError",
    "SandboxExecutor",
    "SandboxSupervisor",
    "detect_isolation",
]
