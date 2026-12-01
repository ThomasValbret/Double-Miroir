"""Object / file storage stub (S3-compatible later)."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ObjectStoreStub:
    """In-memory blob store. Not durable."""

    _blobs: dict[str, bytes] = field(default_factory=dict)

    def put(self, key: str, data: bytes) -> str:
        self._blobs[key] = data
        return f"stub://{key}"

    def get(self, key: str) -> bytes:
        return self._blobs[key]

    def exists(self, key: str) -> bool:
        return key in self._blobs
