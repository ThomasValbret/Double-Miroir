"""Vector search stub (pgvector later)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class VectorStoreStub:
    """No-op vector index with tenant tagging for future isolation tests."""

    _items: list[dict[str, Any]] = field(default_factory=list)

    def upsert(
        self,
        *,
        id: str,
        embedding: list[float],
        metadata: dict[str, Any],
        tenant_id: str,
    ) -> None:
        self._items = [i for i in self._items if i["id"] != id]
        self._items.append(
            {
                "id": id,
                "embedding": embedding,
                "metadata": metadata,
                "tenant_id": tenant_id,
            }
        )

    def search(
        self,
        embedding: list[float],
        *,
        tenant_id: str,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        # Stub: filter by tenant only; ignore similarity.
        del embedding  # unused in stub
        return [i for i in self._items if i["tenant_id"] == tenant_id][:limit]
