"""Revocable application API tokens with server-side fingerprint.

Secret is revealed once at creation; only hash + fingerprint are retained.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from double_miroir.app.auth.crypto import hash_token
from double_miroir.domain.errors import DomainError, IsolationError, NotFoundError


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _fingerprint_secret() -> bytes:
    raw = (os.environ.get("DM_TOKEN_FINGERPRINT_KEY") or "").strip()
    if raw:
        return raw.encode("utf-8")
    # Stable local demo key — production should set DM_TOKEN_FINGERPRINT_KEY.
    return hashlib.sha256(b"double-miroir-api-token-fp").digest()


def server_fingerprint(token_hash: str) -> str:
    """Opaque server fingerprint (HMAC of token hash) — not the secret."""
    dig = hmac.new(_fingerprint_secret(), token_hash.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"fp_{dig[:32]}"


def new_api_token_secret() -> str:
    return f"dm_live_{secrets.token_urlsafe(32)}"


@dataclass
class ApiTokenRecord:
    id: UUID
    account_id: UUID
    profile_id: UUID
    name: str
    token_prefix: str
    token_hash: str
    fingerprint: str
    scopes: dict[str, Any] = field(default_factory=dict)
    rate_limit_per_minute: int | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None
    created_at: datetime = field(default_factory=_utcnow)

    @property
    def active(self) -> bool:
        if self.revoked_at is not None:
            return False
        if self.expires_at is not None and self.expires_at <= _utcnow():
            return False
        return True

    def public_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "account_id": str(self.account_id),
            "profile_id": str(self.profile_id),
            "name": self.name,
            "token_prefix": self.token_prefix,
            "fingerprint": self.fingerprint,
            "scopes": dict(self.scopes),
            "rate_limit_per_minute": self.rate_limit_per_minute,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "revoked_at": self.revoked_at.isoformat() if self.revoked_at else None,
            "last_used_at": self.last_used_at.isoformat() if self.last_used_at else None,
            "created_at": self.created_at.isoformat(),
            "active": self.active,
            # Secret never re-exported.
            "secret_revealed": False,
        }


@dataclass
class ApiTokenService:
    store: Any | None = None

    def __post_init__(self) -> None:
        self._by_hash: dict[str, ApiTokenRecord] = {}
        self._by_id: dict[UUID, ApiTokenRecord] = {}
        # token_id → sliding window timestamps (process-local rate limit).
        self._hits: dict[UUID, list[float]] = {}

    def create(
        self,
        *,
        account_id: UUID,
        profile_id: UUID,
        name: str = "",
        scopes: dict[str, Any] | None = None,
        ttl_hours: int | None = None,
        rate_limit_per_minute: int | None = 60,
        expires_at: datetime | None = None,
    ) -> tuple[ApiTokenRecord, str]:
        """Create token; returns (record, secret_once)."""
        secret = new_api_token_secret()
        th = hash_token(secret)
        now = _utcnow()
        exp = expires_at
        if exp is None and ttl_hours is not None:
            exp = now + timedelta(hours=int(ttl_hours))
        scopes_n = _normalize_scopes(scopes or {})
        rec = ApiTokenRecord(
            id=uuid4(),
            account_id=account_id,
            profile_id=profile_id,
            name=(name or "").strip() or "api",
            token_prefix=secret[:12],
            token_hash=th,
            fingerprint=server_fingerprint(th),
            scopes=scopes_n,
            rate_limit_per_minute=rate_limit_per_minute,
            expires_at=exp,
            created_at=now,
        )
        self._index(rec)
        if self.store is not None:
            self.store.upsert(self._to_row(rec))
        return rec, secret

    def resolve(self, secret: str) -> ApiTokenRecord:
        if not secret or not secret.startswith("dm_live_"):
            raise IsolationError("authentication required")
        th = hash_token(secret)
        rec = self._by_hash.get(th)
        if rec is None and self.store is not None:
            row = self.store.get_by_hash(th)
            if row is not None:
                rec = self._from_row(row)
                self._index(rec)
        if rec is None or not rec.active:
            raise IsolationError("authentication required")
        self._check_rate(rec)
        rec.last_used_at = _utcnow()
        if self.store is not None:
            self.store.touch(rec.id, last_used_at=rec.last_used_at)
        return rec

    def list_for_profile(self, profile_id: UUID) -> list[ApiTokenRecord]:
        if self.store is not None:
            rows = self.store.list_for_profile(profile_id)
            out: list[ApiTokenRecord] = []
            for row in rows:
                rec = self._from_row(row)
                self._index(rec)
                out.append(rec)
            return out
        return [r for r in self._by_id.values() if r.profile_id == profile_id]

    def get(self, token_id: UUID, *, actor: UUID) -> ApiTokenRecord:
        rec = self._by_id.get(token_id)
        if rec is None and self.store is not None:
            # List loads all; fall back to scan by profile.
            for row in self.store.list_for_profile(actor):
                if UUID(str(row["id"])) == token_id:
                    rec = self._from_row(row)
                    self._index(rec)
                    break
        if rec is None:
            raise NotFoundError(f"unknown api token {token_id}")
        if rec.profile_id != actor:
            raise IsolationError("Cross-profile API token access denied")
        return rec

    def revoke(self, token_id: UUID, *, actor: UUID) -> ApiTokenRecord:
        rec = self.get(token_id, actor=actor)
        rec.revoked_at = _utcnow()
        if self.store is not None:
            self.store.revoke(token_id, revoked_at=rec.revoked_at)
        return rec

    def assert_scope(self, rec: ApiTokenRecord, **kwargs: Any) -> None:
        """Enforce conversation/project/sources/ceiling/effort limits when set."""
        scopes = rec.scopes or {}
        conv = kwargs.get("conversation_id")
        if scopes.get("conversation_ids") and conv is not None:
            allowed = {str(x) for x in scopes["conversation_ids"]}
            if str(conv) not in allowed:
                raise DomainError("api token scope denies this conversation")
        proj = kwargs.get("project_id")
        if scopes.get("project_ids") and proj is not None:
            allowed = {str(x) for x in scopes["project_ids"]}
            if str(proj) not in allowed:
                raise DomainError("api token scope denies this project")
        sources = kwargs.get("source_ids") or []
        if scopes.get("source_ids") and sources:
            allowed = {str(x) for x in scopes["source_ids"]}
            for sid in sources:
                if str(sid) not in allowed:
                    raise DomainError("api token scope denies a source")
        effort = (kwargs.get("effort") or "auto").strip().lower()
        if scopes.get("efforts"):
            allowed_e = {str(x).lower() for x in scopes["efforts"]}
            if effort not in allowed_e:
                raise DomainError("api token scope denies this effort")
        ceiling = kwargs.get("max_output_tokens")
        if scopes.get("max_ceiling") is not None and ceiling is not None:
            try:
                cap = int(scopes["max_ceiling"])
                if str(ceiling).lower() != "auto" and int(ceiling) > cap:
                    raise DomainError("api token scope ceiling exceeded")
            except (TypeError, ValueError):
                pass
        providers = scopes.get("providers")
        provider = kwargs.get("provider")
        if providers and provider:
            allowed_p = {str(x).lower() for x in providers}
            if str(provider).lower() not in allowed_p:
                raise DomainError("api token scope denies this provider")
        # Resolved-plan fields (post-admission): connection and model must match scope.
        conn_ids = scopes.get("connection_ids")
        connection_id = kwargs.get("connection_id")
        if conn_ids and connection_id is not None:
            allowed_c = {str(x) for x in conn_ids}
            if str(connection_id) not in allowed_c:
                raise DomainError("api token scope denies this connection")
        models = scopes.get("models")
        model = kwargs.get("model")
        if models and model:
            allowed_m = {str(x) for x in models}
            if str(model) not in allowed_m:
                raise DomainError("api token scope denies this model")

    def _check_rate(self, rec: ApiTokenRecord) -> None:
        limit = rec.rate_limit_per_minute
        if not limit or limit <= 0:
            return
        now = time.time()
        bucket = self._hits.setdefault(rec.id, [])
        cutoff = now - 60.0
        self._hits[rec.id] = [t for t in bucket if t >= cutoff]
        if len(self._hits[rec.id]) >= int(limit):
            raise DomainError("api token rate limit exceeded")
        self._hits[rec.id].append(now)

    def _index(self, rec: ApiTokenRecord) -> None:
        self._by_hash[rec.token_hash] = rec
        self._by_id[rec.id] = rec

    @staticmethod
    def _to_row(rec: ApiTokenRecord) -> dict[str, Any]:
        return {
            "id": rec.id,
            "account_id": rec.account_id,
            "profile_id": rec.profile_id,
            "name": rec.name,
            "token_prefix": rec.token_prefix,
            "token_hash": rec.token_hash,
            "fingerprint": rec.fingerprint,
            "scopes": rec.scopes,
            "rate_limit_per_minute": rec.rate_limit_per_minute,
            "expires_at": rec.expires_at,
            "revoked_at": rec.revoked_at,
            "last_used_at": rec.last_used_at,
            "created_at": rec.created_at,
        }

    @staticmethod
    def _from_row(row: dict[str, Any]) -> ApiTokenRecord:
        return ApiTokenRecord(
            id=UUID(str(row["id"])),
            account_id=UUID(str(row["account_id"])),
            profile_id=UUID(str(row["profile_id"])),
            name=str(row.get("name") or ""),
            token_prefix=str(row["token_prefix"]),
            token_hash=str(row["token_hash"]),
            fingerprint=str(row["fingerprint"]),
            scopes=dict(row.get("scopes") or {}),
            rate_limit_per_minute=row.get("rate_limit_per_minute"),
            expires_at=row.get("expires_at"),
            revoked_at=row.get("revoked_at"),
            last_used_at=row.get("last_used_at"),
            created_at=row.get("created_at") or _utcnow(),
        )


def _normalize_scopes(scopes: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in (
        "conversation_ids",
        "project_ids",
        "source_ids",
        "efforts",
        "providers",
    ):
        if key in scopes and scopes[key] is not None:
            out[key] = [str(x) for x in list(scopes[key])]
    if "max_ceiling" in scopes and scopes["max_ceiling"] is not None:
        out["max_ceiling"] = int(scopes["max_ceiling"])
    # Optional single pins (convenience).
    if scopes.get("conversation_id"):
        out.setdefault("conversation_ids", []).append(str(scopes["conversation_id"]))
    if scopes.get("project_id"):
        out.setdefault("project_ids", []).append(str(scopes["project_id"]))
    return out
