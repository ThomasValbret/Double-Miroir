"""Embedding module with explicit provider routing via the existing gateway.

Providers: openai / openai-compatible / ollama (embeddings HTTP), gemini (embedContent),
mock/local deterministic hash embedding as always-on fallback.
"""

from __future__ import annotations

import hashlib
import math
import os
import struct
from dataclasses import dataclass
from typing import Any, Sequence
from uuid import UUID, uuid4

import httpx

from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.persistence.vector_store import VectorStoreStub


@dataclass(frozen=True)
class EmbeddingResult:
    id: str
    provider: str
    model: str
    embedding: list[float]
    dims: int
    stub: bool = False


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    return sum(a[i] * b[i] for i in range(n))


def local_hash_embedding(text: str, *, dims: int = 64) -> list[float]:
    """Deterministic local embedding (no network) — used as fallback / tests."""
    seed = hashlib.sha256(text.encode("utf-8")).digest()
    out: list[float] = []
    block = seed
    while len(out) < dims:
        for i in range(0, len(block) - 3, 4):
            (val,) = struct.unpack(">i", block[i : i + 4])
            out.append((val % 10_000) / 10_000.0)
            if len(out) >= dims:
                break
        block = hashlib.sha256(block).digest()
    return _l2_normalize(out[:dims])


class EmbeddingService:
    """Route embedding calls by provider name through gateway-known backends."""

    def __init__(
        self,
        gateway: ProviderGateway | None = None,
        *,
        default_provider: str | None = None,
        vector_store: VectorStoreStub | None = None,
        call_port: Any | None = None,
    ) -> None:
        self.gateway = gateway or ProviderGateway()
        self.default_provider = (
            default_provider
            or os.environ.get("DM_EMBEDDING_PROVIDER")
            or self._prefer_provider()
        )
        self.vectors = vector_store or VectorStoreStub()
        self.call_port = call_port
        self._docs: dict[str, dict[str, Any]] = {}

    def _prefer_provider(self) -> str:
        for name in ("gemini", "openai", "openai-compatible", "ollama"):
            if self.gateway.is_available(name):
                # Prefer real HTTP adapters when registered.
                pack = self.gateway.get(name).pack
                if pack.provider in {"gemini", "openai", "openai-compatible", "ollama"}:
                    return name
        return "local"

    def embed(
        self,
        text: str,
        *,
        provider: str | None = None,
        model: str | None = None,
        run_id: UUID | None = None,
        profile_id: UUID | str | None = None,
        tags: set[str] | None = None,
    ) -> EmbeddingResult:
        from double_miroir.app.cache.local import EMBED_CACHE, content_key
        import time

        name = (provider or self.default_provider or "local").strip()
        cache_k = content_key(name, model or "", text, version="embed-v1")
        cached = EMBED_CACHE.get(cache_k)
        if isinstance(cached, EmbeddingResult):
            return cached

        t0 = time.perf_counter()
        err = ""
        ok = True
        result: EmbeddingResult | None = None
        try:
            if name in {"local", "mock", "hash"}:
                emb = local_hash_embedding(text)
                result = EmbeddingResult(
                    id=str(uuid4()),
                    provider="local",
                    model=model or "hash-64",
                    embedding=emb,
                    dims=len(emb),
                    stub=True,
                )
            elif name == "gemini":
                result = self._embed_gemini(text, model=model)
            elif name in {
                "openai",
                "openai-compatible",
                "ollama",
                "azure-openai",
                "mistral",
                "groq",
            }:
                result = self._embed_openai_compat(text, provider=name, model=model)
            else:
                # Unknown → local fallback (explicit, not silent about provider).
                emb = local_hash_embedding(text)
                result = EmbeddingResult(
                    id=str(uuid4()),
                    provider="local",
                    model=f"fallback-after-{name}",
                    embedding=emb,
                    dims=len(emb),
                    stub=True,
                )
            cache_tags = set(tags or ())
            if profile_id is not None:
                cache_tags.add(f"profile:{profile_id}")
            EMBED_CACHE.set(cache_k, result, tags=cache_tags or None)
            return result
        except Exception as exc:  # noqa: BLE001
            ok = False
            err = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            if self.call_port is not None and (result is not None or not ok):
                latency = (time.perf_counter() - t0) * 1000.0
                try:
                    self.call_port.record_embedding(
                        provider=(result.provider if result else name),
                        model=(result.model if result else (model or "")),
                        ok=ok,
                        error=err,
                        latency_ms=latency,
                        dims=(result.dims if result else None),
                        run_id=run_id,
                        stub=bool(result.stub) if result else True,
                    )
                except Exception:
                    pass

    def upsert_memory_vector(
        self,
        *,
        memory_id: UUID,
        text: str,
        tenant_id: str,
        provider: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> EmbeddingResult:
        result = self.embed(
            text,
            provider=provider,
            profile_id=tenant_id,
            tags={f"profile:{tenant_id}", f"memory:{memory_id}"},
        )
        self.vectors.upsert(
            id=str(memory_id),
            embedding=result.embedding,
            metadata={"text": text[:500], "provider": result.provider, **(metadata or {})},
            tenant_id=tenant_id,
        )
        self._docs[str(memory_id)] = {
            "provider": result.provider,
            "model": result.model,
            "embedding": result.embedding,
            "tenant_id": tenant_id,
            "text": text,
        }
        return result

    def delete_memory_vector(
        self, memory_id: UUID, *, tenant_id: str | None = None
    ) -> bool:
        """Drop a memory from the index (forget / purge) — no reappearance in search."""
        key = str(memory_id)
        removed = key in self._docs
        if removed:
            doc = self._docs.pop(key)
            tenant_id = tenant_id or str(doc.get("tenant_id") or "")
        self.vectors.delete(key, tenant_id=tenant_id or None)
        return removed

    def indexed_count(self, *, tenant_id: str | None = None) -> int:
        if tenant_id is None:
            return len(self._docs)
        return sum(1 for d in self._docs.values() if d.get("tenant_id") == tenant_id)

    def search(
        self,
        query: str,
        *,
        tenant_id: str,
        provider: str | None = None,
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        q = self.embed(query, provider=provider)
        # Prefer real cosine over stub tenant filter when we have local docs.
        scored: list[tuple[float, dict[str, Any]]] = []
        for doc_id, doc in self._docs.items():
            if doc["tenant_id"] != tenant_id:
                continue
            score = cosine(q.embedding, doc["embedding"])
            scored.append(
                (
                    score,
                    {
                        "id": doc_id,
                        "score": score,
                        "metadata": {"text": doc["text"][:500], "provider": doc["provider"]},
                        "tenant_id": tenant_id,
                    },
                )
            )
        if scored:
            scored.sort(key=lambda x: x[0], reverse=True)
            return [row for _, row in scored[:limit]]
        # Fall back to vector store stub path.
        return self.vectors.search(q.embedding, tenant_id=tenant_id, limit=limit)

    def _embed_gemini(self, text: str, *, model: str | None) -> EmbeddingResult:
        api_key = (
            os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
        ).strip()
        if not api_key:
            emb = local_hash_embedding(text)
            return EmbeddingResult(
                id=str(uuid4()),
                provider="local",
                model="hash-64",
                embedding=emb,
                dims=len(emb),
                stub=True,
            )
        model_name = (
            model
            or os.environ.get("GEMINI_EMBEDDING_MODEL")
            or "gemini-embedding-001"
        ).strip()
        base = (
            os.environ.get("GEMINI_BASE_URL")
            or "https://generativelanguage.googleapis.com/v1beta"
        ).rstrip("/")
        # Try preferred model then a short fallback list (no key logged).
        candidates = [model_name, "text-embedding-004", "embedding-001"]
        last_status = 0
        data: dict[str, Any] = {}
        values: list[Any] = []
        used_model = model_name
        with httpx.Client(timeout=60.0) as client:
            for cand in candidates:
                url = f"{base}/models/{cand}:embedContent?key={api_key}"
                resp = client.post(
                    url,
                    json={"model": f"models/{cand}", "content": {"parts": [{"text": text}]}},
                )
                last_status = resp.status_code
                if resp.status_code >= 400:
                    continue
                data = resp.json()
                values = list((data.get("embedding") or {}).get("values") or [])
                if values:
                    used_model = cand
                    break
        if not values:
            emb = local_hash_embedding(text)
            return EmbeddingResult(
                id=str(uuid4()),
                provider="local",
                model=f"gemini-error-fallback:{last_status}",
                embedding=emb,
                dims=len(emb),
                stub=True,
            )
        return EmbeddingResult(
            id=str(uuid4()),
            provider="gemini",
            model=used_model,
            embedding=_l2_normalize([float(v) for v in values]),
            dims=len(values),
            stub=False,
        )

    def _embed_openai_compat(
        self, text: str, *, provider: str, model: str | None
    ) -> EmbeddingResult:
        # Resolve base URL / key from common env vars used by HTTP adapters.
        if provider == "ollama":
            base = (os.environ.get("OLLAMA_BASE_URL") or "http://127.0.0.1:11434/v1").rstrip("/")
            key = "ollama"
            model_name = model or os.environ.get("OLLAMA_EMBEDDING_MODEL") or "nomic-embed-text"
        elif provider == "openai":
            base = (os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
            key = (os.environ.get("OPENAI_API_KEY") or "").strip()
            model_name = model or os.environ.get("OPENAI_EMBEDDING_MODEL") or "text-embedding-3-small"
        else:
            base = (os.environ.get("OPENAI_COMPAT_BASE_URL") or "").rstrip("/")
            key = (os.environ.get("OPENAI_COMPAT_API_KEY") or "").strip()
            model_name = model or os.environ.get("OPENAI_COMPAT_EMBEDDING_MODEL") or "text-embedding-3-small"
        if not base or (provider != "ollama" and not key):
            emb = local_hash_embedding(text)
            return EmbeddingResult(
                id=str(uuid4()),
                provider="local",
                model=f"missing-creds-{provider}",
                embedding=emb,
                dims=len(emb),
                stub=True,
            )
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        with httpx.Client(timeout=60.0) as client:
            resp = client.post(
                f"{base}/embeddings",
                headers=headers,
                json={"model": model_name, "input": text},
            )
        if resp.status_code >= 400:
            emb = local_hash_embedding(text)
            return EmbeddingResult(
                id=str(uuid4()),
                provider="local",
                model=f"{provider}-error-fallback:{resp.status_code}",
                embedding=emb,
                dims=len(emb),
                stub=True,
            )
        data = resp.json()
        values = list(((data.get("data") or [{}])[0].get("embedding")) or [])
        if not values:
            emb = local_hash_embedding(text)
            return EmbeddingResult(
                id=str(uuid4()),
                provider="local",
                model=f"{provider}-empty-fallback",
                embedding=emb,
                dims=len(emb),
                stub=True,
            )
        return EmbeddingResult(
            id=str(uuid4()),
            provider=provider,
            model=model_name,
            embedding=_l2_normalize([float(v) for v in values]),
            dims=len(values),
            stub=False,
        )
