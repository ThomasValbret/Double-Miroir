"""Process-local content-addressed cache with versioned namespaces.

Invalidation: forget / correct / rights / version bumps clear matching keys.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass
from typing import Any


def content_key(*parts: Any, version: str = "v1") -> str:
    payload = json.dumps({"v": version, "p": list(parts)}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass
class _Entry:
    value: Any
    created_at: float
    tags: frozenset[str]


class ContentCache:
    """Thread-safe in-process cache for parsing / tokenize / embeddings / summaries."""

    def __init__(self, *, max_entries: int = 2048) -> None:
        self._max = max(64, int(max_entries))
        self._items: dict[str, _Entry] = {}
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> Any | None:
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                self.misses += 1
                return None
            self.hits += 1
            return entry.value

    def set(self, key: str, value: Any, *, tags: set[str] | None = None) -> None:
        with self._lock:
            self._items[key] = _Entry(
                value=value,
                created_at=time.time(),
                tags=frozenset(tags or ()),
            )
            if len(self._items) > self._max:
                # Drop oldest ~10%.
                ordered = sorted(self._items.items(), key=lambda kv: kv[1].created_at)
                for k, _ in ordered[: max(1, len(ordered) // 10)]:
                    self._items.pop(k, None)

    def invalidate(self, *, tag: str | None = None, prefix: str | None = None) -> int:
        with self._lock:
            drop: list[str] = []
            for k, entry in self._items.items():
                if tag and tag in entry.tags:
                    drop.append(k)
                elif prefix and k.startswith(prefix):
                    drop.append(k)
            for k in drop:
                self._items.pop(k, None)
            return len(drop)

    def invalidate_profile(self, profile_id: str) -> int:
        return self.invalidate(tag=f"profile:{profile_id}")

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "entries": len(self._items),
                "hits": self.hits,
                "misses": self.misses,
            }


# Shared process caches (namespaces).
TOKEN_CACHE = ContentCache()
EMBED_CACHE = ContentCache()
SUMMARY_CACHE = ContentCache()
PARSE_CACHE = ContentCache()
