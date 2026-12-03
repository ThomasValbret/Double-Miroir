"""Object / file storage — in-memory stub + durable local volume."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


class ObjectStore(Protocol):
    def put(self, key: str, data: bytes) -> str: ...

    def get(self, key: str) -> bytes: ...

    def exists(self, key: str) -> bool: ...

    def delete(self, key: str) -> None: ...


@dataclass
class ObjectStoreStub:
    """In-memory blob store. Not durable across process restart."""

    _blobs: dict[str, bytes] = field(default_factory=dict)

    def put(self, key: str, data: bytes) -> str:
        self._blobs[key] = data
        return f"stub://{key}"

    def get(self, key: str) -> bytes:
        return self._blobs[key]

    def exists(self, key: str) -> bool:
        return key in self._blobs

    def delete(self, key: str) -> None:
        self._blobs.pop(key, None)


@dataclass
class LocalObjectStore:
    """Durable bytes on a local volume (object-store shaped)."""

    root: Path
    prefix: str = "file"

    def __post_init__(self) -> None:
        self.root = Path(self.root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path_for(self, key: str) -> Path:
        # Flat-safe path: hash directories + basename fragment.
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        safe = key.replace("/", "__").replace("..", "_")
        if len(safe) > 120:
            safe = safe[:80] + "_" + digest[:16]
        return self.root / digest[:2] / digest[2:4] / f"{digest}_{safe}"

    def put(self, key: str, data: bytes) -> str:
        path = self._path_for(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        # Sidecar original key for debugging.
        path.with_suffix(path.suffix + ".key").write_text(key, encoding="utf-8")
        return f"{self.prefix}://{key}"

    def get(self, key: str) -> bytes:
        path = self._path_for(key)
        if not path.is_file():
            raise KeyError(key)
        return path.read_bytes()

    def exists(self, key: str) -> bool:
        return self._path_for(key).is_file()

    def delete(self, key: str) -> None:
        path = self._path_for(key)
        if path.is_file():
            path.unlink()
        meta = path.with_suffix(path.suffix + ".key")
        if meta.is_file():
            meta.unlink()
