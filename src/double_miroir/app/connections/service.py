"""Provider connections: optional, multi-model, secrets encrypted at rest.

Env vars remain a bootstrap path. UI-managed connections never return raw secrets.
Status distinguishes configured / authenticated / inference_ok / verified caps.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from cryptography.fernet import Fernet, InvalidToken

from double_miroir.app.auth.crypto import ensure_fernet_key
from double_miroir.domain.errors import DomainError, NotFoundError, PolicyDeniedError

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

    def __init__(self) -> None:
        self._f = _fernet()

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
    source: str = "ui"  # ui | env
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
            "efforts": list(self.efforts),
            "has_secret": bool(self.api_key_sealed),
            "wire_ids": [f"{self.kind}::{m}" for m in self.models],
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


def validate_endpoint_policy(*, kind: str, base_url: str) -> None:
    """Explicit custom-endpoint policy (Lot 2)."""
    url = (base_url or "").strip()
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
)


class ConnectionService:
    """In-process connection registry (+ optional durable store)."""

    def __init__(self, *, store: Any | None = None, box: SecretBox | None = None) -> None:
        self._items: dict[UUID, ProviderConnection] = {}
        self._store = store
        self._box = box or SecretBox()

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
                [(os.environ.get("GEMINI_MODEL") or "gemini-2.0-flash").strip()],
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
        rows = list(self._items.values())
        if profile_id is not None:
            rows = [c for c in rows if c.profile_id in (None, profile_id)]
        if not include_disabled:
            rows = [c for c in rows if c.enabled]
        rows.sort(key=lambda c: (c.source != "env", c.label.lower()))
        return rows

    def get(self, connection_id: UUID) -> ProviderConnection:
        item = self._items.get(connection_id)
        if item is None:
            raise NotFoundError(f"Unknown connection {connection_id}")
        return item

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
    ) -> ProviderConnection:
        conn = self.get(connection_id)
        if base_url is not None:
            validate_endpoint_policy(kind=conn.kind, base_url=base_url)
            conn.base_url = base_url.strip()
        if label is not None:
            conn.label = label.strip() or conn.label
        if models is not None:
            cleaned = [m.strip() for m in models if m and m.strip()]
            if not cleaned:
                raise DomainError("au moins un modèle requis")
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
        conn.revision += 1
        conn.updated_at = _utcnow()
        self._put(conn)
        return conn

    def disable(self, connection_id: UUID) -> ProviderConnection:
        return self.replace(connection_id, enabled=False)

    def enable(self, connection_id: UUID) -> ProviderConnection:
        return self.replace(connection_id, enabled=True)

    def reveal_secret(self, connection_id: UUID) -> str:
        """Server-only — never put in HTTP responses."""
        conn = self.get(connection_id)
        return self._box.open(conn.api_key_sealed) if conn.api_key_sealed else ""

    def mark_inference(
        self,
        connection_id: UUID,
        *,
        ok: bool,
        capabilities: dict[str, Any] | None = None,
    ) -> ProviderConnection:
        conn = self.get(connection_id)
        conn.inference_ok = bool(ok)
        if ok and capabilities is not None:
            conn.verified_capabilities = dict(capabilities)
        conn.updated_at = _utcnow()
        self._put(conn)
        return conn

    def resolve_wire(
        self, *, provider: str, model: str = "", connection_id: UUID | None = None
    ) -> tuple[ProviderConnection | None, str, str]:
        """Return (connection|None, provider_kind, wire_model)."""
        if connection_id is not None:
            conn = self.get(connection_id)
            if not conn.enabled:
                raise DomainError(f"connexion désactivée: {conn.label}")
            wire_model = (model or (conn.models[0] if conn.models else "")).strip()
            if wire_model and wire_model not in conn.models:
                # Manual gateway ID allowed.
                pass
            return conn, conn.kind, wire_model or _default_model(conn.kind)

        # Wire form provider::model
        kind = provider
        wire_model = model
        if "::" in provider and not model:
            kind, wire_model = provider.split("::", 1)
        matches = [c for c in self.list(include_disabled=False) if c.kind == kind]
        conn = matches[0] if matches else None
        if not wire_model and conn and conn.models:
            wire_model = conn.models[0]
        if not wire_model:
            wire_model = _default_model(kind)
        return conn, kind, wire_model

    def _put(self, conn: ProviderConnection) -> None:
        self._items[conn.id] = conn
        if self._store is not None:
            try:
                self._store.upsert(conn)
            except Exception:
                pass


def _default_model(kind: str) -> str:
    return {
        "openai": "gpt-4o",
        "anthropic": "claude-sonnet-4-5",
        "mistral": "mistral-large-latest",
        "openai-compatible": "gpt-4o-mini",
        "ollama": "llama3.2",
        "gemini": "gemini-2.0-flash",
    }.get(kind, "default")


def connection_to_debug(conn: ProviderConnection) -> dict[str, Any]:
    """Safe dump for tests (still no secret plaintext)."""
    d = asdict(conn)
    d.pop("api_key_sealed", None)
    d["id"] = str(conn.id)
    return d
