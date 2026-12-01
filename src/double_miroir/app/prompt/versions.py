"""Versioned instruction registry (platform / project / profile)."""

from __future__ import annotations

from uuid import UUID

from double_miroir.domain.entities import InstructionLayer, InstructionVersion
from double_miroir.domain.errors import NotFoundError


class InstructionRegistry:
    """In-process registry of versioned instruction blobs."""

    def __init__(self) -> None:
        self._by_id: dict[UUID, InstructionVersion] = {}
        self._by_key: dict[tuple[InstructionLayer, str], InstructionVersion] = {}

    def put(self, version: InstructionVersion) -> InstructionVersion:
        self._by_id[version.id] = version
        self._by_key[(version.layer, version.version)] = version
        return version

    def get(self, version_id: UUID) -> InstructionVersion:
        try:
            return self._by_id[version_id]
        except KeyError as exc:
            raise NotFoundError(f"Unknown instruction version {version_id}") from exc

    def get_by_key(self, layer: InstructionLayer, version: str) -> InstructionVersion:
        try:
            return self._by_key[(layer, version)]
        except KeyError as exc:
            raise NotFoundError(f"Unknown instruction {layer.value}:{version}") from exc

    def ensure(
        self,
        *,
        layer: InstructionLayer,
        version: str,
        content: str,
        untrusted: bool = False,
    ) -> InstructionVersion:
        key = (layer, version)
        existing = self._by_key.get(key)
        if existing is not None:
            if existing.content != content:
                # Same version id must be immutable; bump implied by caller.
                return existing
            return existing
        return self.put(
            InstructionVersion(
                layer=layer,
                version=version,
                content=content,
                untrusted=untrusted,
            )
        )
