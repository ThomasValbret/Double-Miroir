"""Reproducible environment recipes (basic images)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from double_miroir.domain.entities import Environment

# Repo-root relative: sandbox/images/
_IMAGES_DIR = Path(__file__).resolve().parents[3] / "sandbox" / "images"


class EnvironmentRecipe(BaseModel):
    """Pinned, declarative recipe for a sandbox environment."""

    name: str
    version: str = "0.1.0"
    base: str = "python:3.12-slim"
    description: str = ""
    packages: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    network_default: str = "off"
    notes: list[str] = Field(default_factory=list)

    def image_ref(self) -> str:
        return f"dm-recipe://{self.name}@{self.version}"

    def as_public(self) -> dict[str, Any]:
        return {
            **self.model_dump(),
            "image_ref": self.image_ref(),
        }


class RecipeCatalog:
    """Load recipes from sandbox/images/*/recipe.json (+ built-in fallback)."""

    def __init__(self, images_dir: Path | None = None) -> None:
        self.images_dir = images_dir or _IMAGES_DIR
        self._recipes: dict[str, EnvironmentRecipe] = {}
        self._load()

    def _load(self) -> None:
        # Built-in always available even if the tree is missing on install.
        builtin = EnvironmentRecipe(
            name="python-basic",
            version="0.4.0",
            base="python:3.12-slim",
            description="Minimal Python 3.12 recipe for sandboxed execution.",
            packages=["pytest==8.3.3"],
            env={"PYTHONDONTWRITEBYTECODE": "1"},
            network_default="off",
            notes=["Pinned for reproducibility; install runs inside sandbox only."],
        )
        self._recipes[builtin.name] = builtin

        if not self.images_dir.is_dir():
            return
        for recipe_path in sorted(self.images_dir.glob("*/recipe.json")):
            data = json.loads(recipe_path.read_text(encoding="utf-8"))
            recipe = EnvironmentRecipe.model_validate(data)
            self._recipes[recipe.name] = recipe

    def get(self, name: str) -> EnvironmentRecipe:
        return self._recipes[name]

    def list(self) -> list[EnvironmentRecipe]:
        return list(self._recipes.values())

    def materialize(
        self,
        name: str,
        *,
        project_id: UUID | None = None,
        env_id: UUID | None = None,
    ) -> Environment:
        recipe = self.get(name)
        return Environment(
            id=env_id or uuid4(),
            project_id=project_id,
            name=recipe.name,
            image_ref=recipe.image_ref(),
        )
