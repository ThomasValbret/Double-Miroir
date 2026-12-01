"""sandboxd — supervise sandbox environments and executions.

Does not claim to replace kernel / hypervisor isolation. It records which
backend is active, applies policy limits, and owns ephemeral workspaces.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from double_miroir.domain.entities import Environment
from double_miroir.sandboxd.executor import SandboxExecutor
from double_miroir.sandboxd.isolation import IsolationCapabilities, detect_isolation
from double_miroir.sandboxd.limits import DEFAULT_LIMITS, ResourceLimits
from double_miroir.sandboxd.recipes import EnvironmentRecipe, RecipeCatalog


class SandboxSupervisor:
    """Lifecycle owner for Environments + sandboxed runs."""

    def __init__(
        self,
        *,
        catalog: RecipeCatalog | None = None,
        limits: ResourceLimits | None = None,
        capabilities: IsolationCapabilities | None = None,
    ) -> None:
        self.catalog = catalog or RecipeCatalog()
        self.limits = limits or DEFAULT_LIMITS
        self.capabilities = capabilities or detect_isolation()
        self._environments: dict[UUID, Environment] = {}
        self._executor = SandboxExecutor(limits=self.limits, capabilities=self.capabilities)

    @property
    def executor(self) -> SandboxExecutor:
        return self._executor

    def isolation_status(self) -> dict[str, Any]:
        return {
            **self.capabilities.as_public(),
            "limits": self.limits.model_dump(),
        }

    def list_recipes(self) -> list[EnvironmentRecipe]:
        return self.catalog.list()

    def create_environment(
        self,
        recipe_name: str = "python-basic",
        *,
        project_id: UUID | None = None,
        name: str | None = None,
    ) -> Environment:
        env = self.catalog.materialize(recipe_name, project_id=project_id)
        if name:
            env = env.model_copy(update={"name": name})
        self._environments[env.id] = env
        return env

    def get_environment(self, env_id: UUID) -> Environment:
        return self._environments[env_id]

    def list_environments(self, *, project_id: UUID | None = None) -> list[Environment]:
        envs = list(self._environments.values())
        if project_id is not None:
            envs = [e for e in envs if e.project_id == project_id]
        return envs

    def run_code(
        self,
        source: str,
        *,
        environment_id: UUID | None = None,
        workdir_files: dict[str, bytes] | None = None,
        network_enabled: bool = False,
    ) -> dict[str, Any]:
        """Execute code under current isolation; network stays off unless allowed."""
        if network_enabled and not self.limits.network_enabled:
            # Policy: default off. Caller must construct supervisor with
            # limits.network_enabled=True to allow enabling per call.
            raise PermissionError("network remains disabled by sandbox policy")

        limits = self.limits.model_copy(update={"network_enabled": network_enabled})
        executor = SandboxExecutor(limits=limits, capabilities=self.capabilities)
        result = executor.execute_python(source, workdir_files=workdir_files)
        result["environment_id"] = str(environment_id) if environment_id else None
        result["run_id"] = str(uuid4())
        return result
