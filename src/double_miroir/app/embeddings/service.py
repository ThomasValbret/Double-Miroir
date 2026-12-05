"""Embedding module with explicit provider routing via the existing gateway.

Providers: openai / openai-compatible / ollama (embeddings HTTP), gemini (embedContent),
mock/local deterministic hash embedding as always-on fallback.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import threading
from pathlib import Path
from dataclasses import dataclass, replace
from typing import Any, Sequence
from uuid import UUID, uuid4

import httpx

from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.persistence.vector_store import VectorStoreStub
from double_miroir.domain.errors import DomainError


@dataclass(frozen=True)
class EmbeddingResult:
    id: str
    provider: str
    model: str
    embedding: list[float]
    dims: int
    stub: bool = False
    space: str = ""  # connection/revision identity for external vector spaces


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


def local_hash_embedding(text: str, *, dims: int = 64) -> list[float]:
    """Signed token feature hashing, not a semantic embedding model."""
    from double_miroir.app.memory.retrieval import normalized
    vec = [0.0] * dims
    for term in set(re.findall(r"[^\W_]{3,}", normalized(text))):
        digest = hashlib.sha256(term.encode()).digest()
        idx = int.from_bytes(digest[:4], "big") % dims
        vec[idx] += 1.0 if digest[4] & 1 else -1.0
    return _l2_normalize(vec)


_LOCAL_MODEL_LOCK = threading.RLock()
_LOCAL_MODELS: dict[str, Any] = {}


def memory_embedding_provider() -> str:
    """Memory never selects an external provider implicitly."""
    return "local-semantic" if os.environ.get("DM_MEMORY_MODEL_PATH", "").strip() else "local"


def _local_semantic(text: str) -> EmbeddingResult:
    path = Path(os.environ.get("DM_MEMORY_MODEL_PATH", "")).expanduser().resolve()
    if not os.environ.get("DM_MEMORY_MODEL_PATH", "").strip() or not path.is_dir():
        raise RuntimeError("local memory model directory not configured")
    revision = os.environ.get("DM_MEMORY_MODEL_REVISION", "1")
    model_id = hashlib.sha256(f"{path}:{revision}".encode()).hexdigest()[:24]
    with _LOCAL_MODEL_LOCK:
        if model_id not in _LOCAL_MODELS:
            from sentence_transformers import SentenceTransformer
            _LOCAL_MODELS[model_id] = SentenceTransformer(
                str(path), device="cpu", local_files_only=True, trust_remote_code=False)
        model = _LOCAL_MODELS[model_id]
        values = model.encode(text, normalize_embeddings=True).tolist()
    vec = _l2_normalize([float(x) for x in values])
    if not vec or not all(math.isfinite(x) for x in vec):
        raise RuntimeError("invalid local model vector")
    return EmbeddingResult(id=str(uuid4()), provider="local-semantic", model=model_id,
                           embedding=vec, dims=len(vec), stub=False)


class EmbeddingService:
    """Route embedding calls by provider name through gateway-known backends."""

    def __init__(
        self,
        gateway: ProviderGateway | None = None,
        *,
        default_provider: str | None = None,
        vector_store: VectorStoreStub | None = None,
        call_port: Any | None = None,
        connections: Any | None = None,
    ) -> None:
        self.gateway = gateway or ProviderGateway()
        self.connections = connections
        self.default_provider = (
            default_provider
            or os.environ.get("DM_EMBEDDING_PROVIDER")
            or "local"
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
        connection_id: UUID | None = None,
        run_id: UUID | None = None,
        profile_id: UUID | str | None = None,
        tags: set[str] | None = None,
    ) -> EmbeddingResult:
        from double_miroir.app.cache.local import EMBED_CACHE, content_key
        import time

        name = (provider or self.default_provider or "local").strip()
        conn = None
        space = ""
        if self.connections is not None and (connection_id is not None or name not in {"local", "local-semantic", "mock", "hash"}):
            if profile_id is None:
                raise DomainError("External embeddings require an authorized profile")
            try:
                actor = UUID(str(profile_id))
            except ValueError as exc:
                raise DomainError("Invalid embedding profile") from exc
            conn, name, _ = self.connections.resolve_wire(
                provider=name, connection_id=connection_id, profile_id=actor
            )
            if conn is None:
                raise DomainError("No authorized embedding connection")
            space = f"{conn.id}:{conn.revision}"
        elif connection_id is not None:
            raise DomainError("Embedding connection authority unavailable")
        if conn is not None and not model:
            env_name = {"openai": "OPENAI_EMBEDDING_MODEL", "mistral": "MISTRAL_EMBEDDING_MODEL",
                        "ollama": "OLLAMA_EMBEDDING_MODEL", "openai-compatible": "OPENAI_COMPAT_EMBEDDING_MODEL",
                        "gemini": "GEMINI_EMBEDDING_MODEL"}.get(name)
            model = (os.environ.get(env_name) or None) if env_name else None
        model_key = model or ""
        if name == "local-semantic":
            model_key = (os.environ.get("DM_MEMORY_MODEL_PATH", "") + ":" +
                         os.environ.get("DM_MEMORY_MODEL_REVISION", "1"))
        # Scope query caches too; no cross-profile reuse of memory-derived data.
        cache_k = content_key(name, model_key, space, str(profile_id or ""), text, version="embed-v3")
        cached = EMBED_CACHE.get(cache_k)
        if isinstance(cached, EmbeddingResult):
            if conn is not None:
                self.connections.reveal_secret(conn.id, expected_revision=conn.revision)
            return cached

        t0 = time.perf_counter()
        err = ""
        ok = True
        result: EmbeddingResult | None = None
        try:
            if conn is not None:
                result = self._embed_connection(text, conn, model=model)
                result = replace(result, space=space)
            elif name == "local-semantic":
                result = _local_semantic(text)
            elif name in {"local", "mock", "hash"}:
                emb = local_hash_embedding(text)
                result = EmbeddingResult(
                    id=str(uuid4()),
                    provider="local",
                    model=model or "token-hash-64-v2",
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
                "mistral",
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
            # Never cache an error/missing-credential fallback as a real result.
            if not result.stub or name in {"local", "mock", "hash"}:
                EMBED_CACHE.set(cache_k, result, tags=cache_tags or None)
            return result
        except Exception as exc:  # noqa: BLE001
            ok = False
            err = type(exc).__name__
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
            metadata={"text": text[:500], "provider": result.provider, "model": result.model,
                      "stub": result.stub, "space": result.space, **(metadata or {})},
            tenant_id=tenant_id,
        )
        self._docs[str(memory_id)] = {
            "provider": result.provider,
            "model": result.model,
            "space": result.space,
            "stub": result.stub,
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
        q = self.embed(query, provider=provider, profile_id=tenant_id)
        # Prefer real cosine over stub tenant filter when we have local docs.
        scored: list[tuple[float, dict[str, Any]]] = []
        for doc_id, doc in self._docs.items():
            if (doc["tenant_id"] != tenant_id or doc["provider"] != q.provider
                    or doc["model"] != q.model or doc.get("space", "") != q.space or len(doc["embedding"]) != q.dims):
                continue
            score = cosine(q.embedding, doc["embedding"])
            scored.append(
                (
                    score,
                    {
                        "id": doc_id,
                        "score": score,
                        "metadata": {"text": doc["text"][:500], "provider": doc["provider"],
                                     "model": doc["model"], "stub": doc.get("stub", True)},
                        "tenant_id": tenant_id,
                    },
                )
            )
        if scored:
            scored.sort(key=lambda x: x[0], reverse=True)
            return [row for _, row in scored[:limit]]
        # Fall back to vector store stub path.
        return [row for row in self.vectors.search(q.embedding, tenant_id=tenant_id, limit=limit)
                if (row.get("metadata") or {}).get("provider") == q.provider
                and (row.get("metadata") or {}).get("model") == q.model
                and (row.get("metadata") or {}).get("space", "") == q.space
                and len(row.get("embedding") or []) == q.dims]

    def _embed_connection(self, text: str, conn: Any, *, model: str | None) -> EmbeddingResult:
        """One explicitly admitted endpoint; no fallback to another key/model."""
        defaults = {
            "openai": ("https://api.openai.com/v1", "text-embedding-3-small"),
            "mistral": ("https://api.mistral.ai/v1", "mistral-embed"),
            "ollama": ("http://127.0.0.1:11434/v1", "nomic-embed-text"),
            "openai-compatible": ("", ""),
            "gemini": ("https://generativelanguage.googleapis.com/v1beta", "gemini-embedding-001"),
        }
        if conn.kind not in defaults:
            raise DomainError("Embeddings unsupported for this connection kind")
        default_base, default_model = defaults[conn.kind]
        base = (conn.base_url or default_base).rstrip("/")
        model_env = {"openai": "OPENAI_EMBEDDING_MODEL", "mistral": "MISTRAL_EMBEDDING_MODEL",
                     "ollama": "OLLAMA_EMBEDDING_MODEL", "openai-compatible": "OPENAI_COMPAT_EMBEDDING_MODEL",
                     "gemini": "GEMINI_EMBEDDING_MODEL"}
        wire = (model or os.environ.get(model_env[conn.kind]) or default_model).strip()
        if not base or not wire:
            raise DomainError("Explicit embedding model and endpoint required")
        key = self.connections.reveal_secret(conn.id, expected_revision=conn.revision)
        if not key and conn.kind != "ollama":
            raise DomainError("Missing embedding credentials")
        if conn.kind == "gemini":
            # Use header authentication, not a secret-bearing URL.
            headers = {"x-goog-api-key": key}
            path = f"{base}/models/{wire.removeprefix('models/')}:embedContent"
            body = {"model": f"models/{wire.removeprefix('models/')}", "content": {"parts": [{"text": text}]}}
        else:
            headers = {"Authorization": f"Bearer {key or 'ollama'}"}
            path = f"{base}/embeddings"
            body = {"model": wire, "input": text}
        with httpx.Client(timeout=60.0, follow_redirects=False) as client:
            response = client.post(path, headers=headers, json=body)
        if not 200 <= response.status_code < 300:
            raise DomainError(f"Embedding request failed (HTTP {response.status_code})")
        try:
            data = response.json()
            values = (data["embedding"]["values"] if conn.kind == "gemini"
                      else data["data"][0]["embedding"])
            vector = [float(v) for v in values]
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            raise DomainError("Invalid embedding response") from exc
        if not vector or not all(math.isfinite(v) for v in vector) or not any(vector):
            raise DomainError("Invalid embedding vector")
        # A concurrent rotation/revocation invalidates the response too.
        self.connections.reveal_secret(conn.id, expected_revision=conn.revision)
        return EmbeddingResult(id=str(uuid4()), provider=conn.kind, model=wire,
                               embedding=_l2_normalize(vector), dims=len(vector))

    def _embed_gemini(self, text: str, *, model: str | None) -> EmbeddingResult:
        api_key = (
            os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
        ).strip()
        if not api_key:
            emb = local_hash_embedding(text)
            return EmbeddingResult(
                id=str(uuid4()),
                provider="local",
                model="token-hash-64-v2",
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
        elif provider == "mistral":
            base = (os.environ.get("MISTRAL_BASE_URL") or "https://api.mistral.ai/v1").rstrip("/")
            key = (os.environ.get("MISTRAL_API_KEY") or "").strip()
            model_name = model or os.environ.get("MISTRAL_EMBEDDING_MODEL") or "mistral-embed"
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
