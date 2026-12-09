"""Provider connections: optional, multi-model, secrets encrypted at rest.

Env vars remain a bootstrap path. UI-managed connections never return raw secrets.
Status distinguishes configured / authenticated / inference_ok / verified caps.
Durable store (Postgres or memory) survives process restart when wired.
"""

from __future__ import annotations

import base64
import hashlib
import os
from dataclasses import asdict, dataclass, field, replace as copy_dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from cryptography.fernet import Fernet, InvalidToken

from double_miroir.app.auth.crypto import ensure_fernet_key
from double_miroir.domain.errors import DomainError, IsolationError, NotFoundError, PolicyDeniedError

# Custom endpoints must be explicitly allowed (localhost / private / https).
_BLOCKED_HOST_SUFFIXES = (".onion",)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _fernet() -> Fernet:
    key = ensure_fernet_key()
    # ensure_fernet_key already returns urlsafe-b64 of 32 bytes when ephemeral.
    try:
        return Fernet(key)
    except Exception:
        digest = base64.urlsafe_b64encode(hashlib.sha256(key).digest())
        return Fernet(digest)


class SecretBox:
    """Symmetric wrap for API keys — never log plaintext."""

    def __init__(self, *, key: bytes | None = None) -> None:
        self._f = Fernet(key) if key is not None else _fernet()

    def seal(self, plaintext: str) -> str:
        if not plaintext:
            return ""
        return self._f.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def open(self, token: str) -> str:
        if not token:
            return ""
        try:
            return self._f.decrypt(token.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise DomainError("invalid sealed secret") from exc


@dataclass
class ProviderConnection:
    id: UUID
    kind: str
    label: str
    models: list[str] = field(default_factory=list)
    base_url: str = ""
    enabled: bool = True
    revision: int = 1
    source: str = "ui"  # ui | env | legacy
    # Lifecycle qualification (Lot 2).
    configured: bool = False
    authenticated: bool = False
    inference_ok: bool = False
    verified_capabilities: dict[str, Any] = field(default_factory=dict)
    efforts: list[str] = field(default_factory=lambda: ["auto", "rapide", "approfondi"])
    profile_id: UUID | None = None
    created_at: datetime = field(default_factory=_utcnow)
    updated_at: datetime = field(default_factory=_utcnow)
    # Sealed only — never serialized to clients.
    api_key_sealed: str = field(default="", repr=False)

    def public_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "kind": self.kind,
            "label": self.label,
            "models": list(self.models),
            "base_url": self.base_url,
            "enabled": self.enabled,
            "revision": self.revision,
            "source": self.source,
            "configured": self.configured,
            "authenticated": self.authenticated,
            "inference_ok": self.inference_ok,
            "verified_capabilities": dict(self.verified_capabilities),
            "effective_capabilities": effective_capabilities(self),
            "efforts": list(self.efforts),
            "has_secret": bool(self.api_key_sealed),
            "profile_id": str(self.profile_id) if self.profile_id else None,
            "wire_ids": [f"{self.kind}::{m}" for m in self.models],
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }

    def identity_freeze(self, *, model: str = "") -> dict[str, Any]:
        """Snapshot frozen for a turn (identity + revision + endpoint + model)."""
        wire_model = (model or (self.models[0] if self.models else "")).strip()
        return {
            "connection_id": str(self.id),
            "kind": self.kind,
            "label": self.label,
            "revision": int(self.revision),
            "endpoint": self.base_url,
            "model": wire_model,
            "wire_id": f"{self.kind}::{wire_model}" if wire_model else self.kind,
            "source": self.source,
            "profile_id": str(self.profile_id) if self.profile_id else None,
        }


def _probe_key(*, endpoint: str, model: str, revision: int) -> str:
    return f"{(endpoint or '').rstrip('/') }::{model or ''}@{int(revision)}"


def effective_capabilities(
    conn: ProviderConnection,
    *,
    declared: dict[str, Any] | None = None,
    model: str = "",
    endpoint: str = "",
) -> dict[str, Any]:
    """Declared pack caps refined by verified probe for endpoint+model+revision.

    A successful text inference does not qualify vision/tools/effort — those
    need their own probe entries under ``verified_capabilities['probes']``.
    """
    base = dict(declared or {})
    if not base:
        base = {
            "streaming": True,
            "tools": True,
            "structured_json": True,
            "vision": False,
            "cache_prefix": False,
            "context_tokens": 8192,
        }
    raw = dict(conn.verified_capabilities or {})
    probes = dict(raw.get("probes") or {})
    endpoint_eff = endpoint or conn.base_url or ""
    model_eff = model or (conn.models[0] if conn.models else "")
    probe: dict[str, Any] = {}
    if probes and model_eff:
        exact = _probe_key(endpoint=endpoint_eff, model=model_eff, revision=conn.revision)
        probe = dict(probes.get(exact) or {})
        if not probe:
            # Same model + endpoint, any recorded revision.
            for _k, v in probes.items():
                if not isinstance(v, dict):
                    continue
                if str(v.get("model") or "") != model_eff:
                    continue
                if endpoint_eff and str(v.get("endpoint") or "").rstrip("/") != endpoint_eff.rstrip("/"):
                    continue
                probe = dict(v)
                break
    elif not probes:
        # Legacy flat fields (pre-probe map) count as a text-inference probe.
        probe = {k: v for k, v in raw.items() if k not in {"probes", "last_probe_kind"}}
    # Model requested with no matching probe → stay on declared caps.
    verified = probe
    if not verified:
        return {**base, "source": "declared", "inference_ok": bool(conn.inference_ok)}
    out = dict(base)
    for key in ("streaming", "tools", "structured_json", "vision", "cache_prefix", "cited_search", "code_exec"):
        if key in verified:
            # Effective = AND of declared and verified when both bools.
            if isinstance(out.get(key), bool) and isinstance(verified[key], bool):
                out[key] = bool(out[key]) and bool(verified[key])
            else:
                out[key] = verified[key]
    if "context_tokens" in verified:
        try:
            declared_ctx = int(out.get("context_tokens") or 8192)
            verified_ctx = int(verified["context_tokens"])
            out["context_tokens"] = min(declared_ctx, verified_ctx) if verified_ctx > 0 else declared_ctx
        except (TypeError, ValueError):
            pass
    out["source"] = "verified"
    out["inference_ok"] = bool(conn.inference_ok)
    out["probe_kind"] = verified.get("probe_kind") or raw.get("last_probe_kind") or "text_inference"
    out["probe_model"] = verified.get("model") or model_eff
    out["probe_endpoint"] = verified.get("endpoint") or endpoint_eff
    return out


def validate_endpoint_policy(*, kind: str, base_url: str) -> None:
    """Explicit custom-endpoint policy (Lot 2)."""
    url = (base_url or "").strip()
    if kind == "ollama-cloud":
        from double_miroir.adapters.providers.ollama_cloud import BASE_URL
        if url and url.rstrip("/") != BASE_URL:
            raise PolicyDeniedError("Ollama Cloud : endpoint officiel uniquement.")
        return
    if kind == "allmodels":
        from double_miroir.adapters.providers.allmodels import BASE_URL
        if url and url.rstrip("/") != BASE_URL:
            raise PolicyDeniedError("AllModels : endpoint officiel uniquement.")
        return
    if kind == "ollama":
        if not url:
            return
        low = url.lower()
        if not (
            low.startswith("http://127.0.0.1")
            or low.startswith("http://localhost")
            or low.startswith("https://")
        ):
            raise PolicyDeniedError(
                "Ollama: base_url doit être localhost/127.0.0.1 ou https://"
            )
        return
    if not url:
        return
    low = url.lower()
    if any(low.rstrip("/").endswith(s) for s in _BLOCKED_HOST_SUFFIXES):
        raise PolicyDeniedError("endpoint interdit par politique")
    if not (low.startswith("https://") or low.startswith("http://127.0.0.1") or low.startswith("http://localhost")):
        raise PolicyDeniedError(
            "Endpoint personnalisé: https:// requis (ou http://localhost pour démo locale)"
        )


KNOWN_KINDS = (
    "openai",
    "anthropic",
    "mistral",
    "openai-compatible",
    "ollama",
    "gemini",
    "allmodels",
    "ollama-cloud",
)


class ConnectionService:
    """Connection registry with optional durable store + owner ACL."""

    def __init__(self, *, store: Any | None = None, box: SecretBox | None = None) -> None:
        self._items: dict[UUID, ProviderConnection] = {}
        self._store = store
        self._box = box or SecretBox()
        if self._store is not None:
            self._reload_from_store()

    def _reload_from_store(self) -> None:
        if self._store is None:
            return
        rows = self._store.list_all()
        self._items = {c.id: c for c in rows}

    def bootstrap_from_env(self) -> list[ProviderConnection]:
        """Materialize env-based connections without requiring all four."""
        created: list[ProviderConnection] = []
        specs: list[tuple[str, str, tuple[str, ...], str, list[str]]] = [
            (
                "openai",
                "OpenAI",
                ("OPENAI_API_KEY",),
                (os.environ.get("OPENAI_BASE_URL") or "").strip(),
                [
                    (os.environ.get("OPENAI_MODEL") or "gpt-4o").strip(),
                    "gpt-4o-mini",
                ],
            ),
            (
                "anthropic",
                "Anthropic",
                ("ANTHROPIC_API_KEY",),
                "",
                [(os.environ.get("ANTHROPIC_MODEL") or "claude-sonnet-4-5").strip()],
            ),
            (
                "mistral",
                "Mistral",
                ("MISTRAL_API_KEY",),
                (os.environ.get("MISTRAL_BASE_URL") or "").strip(),
                [(os.environ.get("MISTRAL_MODEL") or "mistral-large-latest").strip()],
            ),
            (
                "openai-compatible",
                "OpenAI-compatible",
                ("OPENAI_COMPAT_BASE_URL", "OPENAI_COMPAT_API_KEY"),
                (os.environ.get("OPENAI_COMPAT_BASE_URL") or "").strip(),
                [(os.environ.get("OPENAI_COMPAT_MODEL") or "gpt-4o-mini").strip()],
            ),
            (
                "gemini",
                "Gemini",
                ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
                "",
                [(os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()],
            ),
            (
                "ollama",
                "Ollama (local)",
                (),
                (os.environ.get("OLLAMA_BASE_URL") or "").strip(),
                [(os.environ.get("OLLAMA_MODEL") or "llama3.2").strip()],
            ),
        ]
        for kind, label, env_vars, base_url, models in specs:
            if kind == "ollama":
                enabled_flag = (os.environ.get("OLLAMA_ENABLED") or "").strip().lower() in {
                    "1",
                    "true",
                    "yes",
                }
                if not enabled_flag and not base_url:
                    continue
                if not base_url:
                    base_url = "http://127.0.0.1:11434/v1"
                key = (os.environ.get("OLLAMA_API_KEY") or "ollama").strip()
            elif kind == "gemini":
                key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
                if not key:
                    continue
            else:
                if any(not (os.environ.get(v) or "").strip() for v in env_vars):
                    continue
                key = ""
                for v in env_vars:
                    if v.endswith("KEY"):
                        key = (os.environ.get(v) or "").strip()
                        break
            # Dedupe by kind+source=env
            existing = next(
                (c for c in self._items.values() if c.kind == kind and c.source == "env"),
                None,
            )
            if existing:
                continue
            conn = ProviderConnection(
                id=uuid4(),
                kind=kind,
                label=label,
                models=list(dict.fromkeys([m for m in models if m])),
                base_url=base_url,
                enabled=True,
                source="env",
                configured=True,
                authenticated=bool(key) or kind == "ollama",
                api_key_sealed=self._box.seal(key) if key else "",
            )
            self._put(conn)
            created.append(conn)
        return created

    def list(
        self,
        *,
        include_disabled: bool = True,
        profile_id: UUID | None = None,
    ) -> list[ProviderConnection]:
        if self._store is not None:
            self._reload_from_store()
        rows = list(self._items.values())
        if profile_id is not None:
            rows = [c for c in rows if c.profile_id in (None, profile_id)]
        if not include_disabled:
            rows = [c for c in rows if c.enabled]
        rows.sort(key=lambda c: (c.source != "env", c.label.lower(), str(c.id)))
        return rows

    def get(self, connection_id: UUID) -> ProviderConnection:
        item = self._items.get(connection_id)
        if self._store is not None:
            # Disable/rotation in another process must invalidate cached keys.
            try:
                item = self._store.get(connection_id)
            except Exception as exc:
                raise DomainError("Connection authority unavailable") from exc
            if item is not None:
                self._items[item.id] = item
            else:
                self._items.pop(connection_id, None)
        if item is None:
            raise NotFoundError(f"Unknown connection {connection_id}")
        return item

    def require_owner(
        self,
        connection_id: UUID,
        *,
        profile_id: UUID | None,
        allow_shared: bool = False,
    ) -> ProviderConnection:
        """Owner check on every mutate / reveal op."""
        conn = self.get(connection_id)
        if conn.profile_id is None:
            if allow_shared or conn.source in {"env", "legacy"}:
                return conn
            raise IsolationError("connexion sans propriétaire")
        if profile_id is None or conn.profile_id != profile_id:
            raise IsolationError("connexion d'un autre profil")
        return conn

    def add(
        self,
        *,
        kind: str,
        label: str = "",
        api_key: str = "",
        base_url: str = "",
        models: list[str] | None = None,
        profile_id: UUID | None = None,
        enabled: bool = True,
    ) -> ProviderConnection:
        kind = (kind or "").strip().lower()
        if kind not in KNOWN_KINDS:
            raise DomainError(f"kind inconnu: {kind} (attendus: {', '.join(KNOWN_KINDS)})")
        validate_endpoint_policy(kind=kind, base_url=base_url)
        models = [m.strip() for m in (models or []) if m and m.strip()]
        if not models:
            models = [_default_model(kind)]
        if kind == "allmodels":
            from double_miroir.adapters.providers.allmodels import split_model
            for model in models:
                split_model(model)
        conn = ProviderConnection(
            id=uuid4(),
            kind=kind,
            label=label.strip() or kind,
            models=models,
            base_url=(base_url or "").strip(),
            enabled=enabled,
            source="ui",
            configured=True,
            authenticated=bool(api_key) or kind == "ollama",
            profile_id=profile_id,
            api_key_sealed=self._box.seal(api_key) if api_key else "",
        )
        self._put(conn)
        return conn

    def replace(
        self,
        connection_id: UUID,
        *,
        label: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        models: list[str] | None = None,
        enabled: bool | None = None,
        actor: UUID | None = None,
        expected_revision: int | None = None,
    ) -> ProviderConnection:
        if actor is not None:
            conn = self.require_owner(connection_id, profile_id=actor, allow_shared=True)
        else:
            conn = self.get(connection_id)
        previous_revision = conn.revision
        if expected_revision is not None and expected_revision != previous_revision:
            raise DomainError("Connection changed concurrently; reload settings")
        conn = copy_dataclass(conn, models=list(conn.models), verified_capabilities=dict(conn.verified_capabilities))
        if base_url is not None:
            validate_endpoint_policy(kind=conn.kind, base_url=base_url)
            conn.base_url = base_url.strip()
        if label is not None:
            conn.label = label.strip() or conn.label
        if models is not None:
            cleaned = [m.strip() for m in models if m and m.strip()]
            if not cleaned:
                raise DomainError("au moins un modèle requis")
            if conn.kind == "allmodels":
                from double_miroir.adapters.providers.allmodels import split_model
                for model in cleaned:
                    split_model(model)
            conn.models = cleaned
        if enabled is not None:
            conn.enabled = bool(enabled)
        if api_key is not None:
            if api_key == "":
                conn.api_key_sealed = ""
                conn.authenticated = conn.kind == "ollama"
            else:
                conn.api_key_sealed = self._box.seal(api_key)
                conn.authenticated = True
            # New secret invalidates prior inference qualification.
            conn.inference_ok = False
            conn.verified_capabilities = {}
        # Every changed wire identity invalidates the previously verified pack.
        if base_url is not None or models is not None or enabled is not None:
            conn.inference_ok = False
            conn.verified_capabilities = {}
        conn.revision += 1
        conn.updated_at = _utcnow()
        if self._store is not None and hasattr(self._store, "replace_revision"):
            if not self._store.replace_revision(conn, expected_revision=previous_revision):
                raise DomainError("Connection changed concurrently; reload settings")
            self._items[conn.id] = conn
        else:
            self._put(conn)
        return conn

    def disable(self, connection_id: UUID, *, actor: UUID | None = None) -> ProviderConnection:
        return self.replace(connection_id, enabled=False, actor=actor)

    def enable(self, connection_id: UUID, *, actor: UUID | None = None) -> ProviderConnection:
        return self.replace(connection_id, enabled=True, actor=actor)

    def renew_key(
        self,
        connection_id: UUID,
        api_key: str,
        *,
        actor: UUID | None = None,
    ) -> ProviderConnection:
        """Rotate secret — bumps revision and clears inference_ok."""
        if not (api_key or "").strip():
            raise DomainError("api_key requis pour renouveler")
        return self.replace(connection_id, api_key=api_key.strip(), actor=actor)

    def reveal_secret(
        self, connection_id: UUID, *, actor: UUID | None = None,
        expected_revision: int | None = None,
    ) -> str:
        """Server-only — never put in HTTP responses."""
        if actor is not None:
            conn = self.require_owner(connection_id, profile_id=actor, allow_shared=True)
        else:
            conn = self.get(connection_id)
        if expected_revision is not None and (conn.revision != expected_revision or not conn.enabled):
            raise DomainError("connection changed before materialization")
        return self._box.open(conn.api_key_sealed) if conn.api_key_sealed else ""

    def mark_inference(
        self,
        connection_id: UUID,
        *,
        ok: bool,
        capabilities: dict[str, Any] | None = None,
        actor: UUID | None = None,
        model: str = "",
        probe_kind: str = "text_inference",
        expected_revision: int | None = None,
    ) -> ProviderConnection:
        if actor is not None:
            conn = self.require_owner(connection_id, profile_id=actor, allow_shared=True)
        else:
            conn = self.get(connection_id)
        if not conn.enabled or (expected_revision is not None and conn.revision != expected_revision):
            raise DomainError("connection changed during probe")
        revision = conn.revision
        conn = copy_dataclass(conn)
        conn.inference_ok = bool(ok)
        if ok and capabilities is not None:
            model_eff = (model or (conn.models[0] if conn.models else "")).strip()
            endpoint = conn.base_url or ""
            key = _probe_key(endpoint=endpoint, model=model_eff, revision=conn.revision)
            prev = dict(conn.verified_capabilities or {})
            probes = dict(prev.get("probes") or {})
            probes[key] = {
                **dict(capabilities),
                "probe_kind": probe_kind,
                "model": model_eff,
                "endpoint": endpoint,
                "revision": int(conn.revision),
            }
            # Flat fields = last text probe for backward-compatible public_dict.
            flat = {k: v for k, v in capabilities.items()}
            conn.verified_capabilities = {
                **flat,
                "probes": probes,
                "last_probe_kind": probe_kind,
            }
        conn.updated_at = _utcnow()
        if self._store is not None and hasattr(self._store, "record_probe"):
            if not self._store.record_probe(conn, expected_revision=revision):
                raise DomainError("connection changed during probe")
            self._items[conn.id] = conn
        else:
            self._put(conn)
        return conn

    def resolve_wire(
        self,
        *,
        provider: str,
        model: str = "",
        connection_id: UUID | None = None,
        profile_id: UUID | None = None,
    ) -> tuple[ProviderConnection | None, str, str]:
        """Return (connection|None, provider_kind, wire_model).

        When connection_id is set, that endpoint/secret wins (A≠B).
        Multiple same-kind connections without an explicit id are refused.
        """
        if connection_id is not None:
            conn = self.get(connection_id)
            if profile_id is not None and conn.profile_id not in (None, profile_id):
                raise IsolationError("connexion d'un autre profil")
            if not conn.enabled:
                raise DomainError(f"connexion désactivée: {conn.label}")
            wire_model = (model or (conn.models[0] if conn.models else "")).strip()
            return conn, conn.kind, wire_model or _default_model(conn.kind)

        # Wire form provider::model
        kind = provider
        wire_model = model
        if "::" in provider and not model:
            kind, wire_model = provider.split("::", 1)
        matches = [
            c
            for c in self.list(include_disabled=False, profile_id=profile_id)
            if c.kind == kind
        ]
        if len(matches) > 1:
            raise DomainError(
                f"plusieurs connexions « {kind} » — choisissez connection_id explicitement"
            )
        conn = matches[0] if matches else None
        if conn is None:
            if kind.startswith("conn:") or any(c.kind == kind for c in self.list()):
                raise DomainError("No authorized enabled connection for provider")
        if not wire_model and conn and conn.models:
            wire_model = conn.models[0]
        if not wire_model:
            wire_model = _default_model(kind)
        return conn, kind, wire_model

    def _put(self, conn: ProviderConnection) -> None:
        """Persist first when a durable store is wired, then update memory.

        A rejected durable write must not be announced as a committed revision.
        """
        if self._store is not None:
            try:
                self._store.upsert(conn)
            except Exception as exc:  # noqa: BLE001 — surface to caller/API
                raise DomainError(f"échec persistance connexion: {exc}") from exc
        self._items[conn.id] = conn


def _default_model(kind: str) -> str:
    return {
        "openai": "gpt-4o",
        "anthropic": "claude-sonnet-4-5",
        "mistral": "mistral-large-latest",
        "openai-compatible": "gpt-4o-mini",
        "ollama": "llama3.2",
        "gemini": "gemini-3.5-flash-lite",
        "allmodels": "deepseek/deepseek-v4.1-flash-abliterated",
        "ollama-cloud": "gemma4:31b",
    }.get(kind, "default")


def connection_to_debug(conn: ProviderConnection) -> dict[str, Any]:
    """Safe dump for tests (still no secret plaintext)."""
    d = asdict(conn)
    d.pop("api_key_sealed", None)
    d["id"] = str(conn.id)
    return d
