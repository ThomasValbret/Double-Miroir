"""Vector search with tenant isolation (in-memory cosine; pgvector later)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Sequence


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    dot = sum(a[i] * b[i] for i in range(n))
    na = math.sqrt(sum(a[i] * a[i] for i in range(n))) or 1.0
    nb = math.sqrt(sum(b[i] * b[i] for i in range(n))) or 1.0
    return dot / (na * nb)


@dataclass
class VectorStoreStub:
    """In-memory vector index with mandatory tenant tagging."""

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

    def delete(self, id: str, *, tenant_id: str | None = None) -> bool:
        before = len(self._items)
        self._items = [
            i
            for i in self._items
            if not (
                i["id"] == id
                and (tenant_id is None or i["tenant_id"] == tenant_id)
            )
        ]
        return len(self._items) < before

    def search(
        self,
        embedding: list[float],
        *,
        tenant_id: str,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        scored: list[tuple[float, dict[str, Any]]] = []
        for item in self._items:
            if item["tenant_id"] != tenant_id:
                continue
            score = _cosine(embedding, item["embedding"])
            row = dict(item)
            row["score"] = score
            scored.append((score, row))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [row for _, row in scored[:limit]]

