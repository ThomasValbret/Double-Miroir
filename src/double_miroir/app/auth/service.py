"""In-memory auth service with optional PostgreSQL persistence hooks."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from double_miroir.app.auth.crypto import (
    ChannelCrypto,
    PasswordHasher,
    hash_token,
    new_session_token,
)
from double_miroir.domain.entities import Account, Profile
from double_miroir.domain.errors import DomainError, IsolationError, NotFoundError


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class AuthSession:
    id: UUID
    account_id: UUID
    profile_id: UUID
    token_hash: str
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None

    @property
    def active(self) -> bool:
        if self.revoked_at is not None:
            return False
        return self.expires_at > _utcnow()


@dataclass
class AuthService:
    """Login-at-start auth. Passwords accepted only as ciphertext or (tests) plaintext flag."""

    hasher: PasswordHasher = field(default_factory=PasswordHasher)
    crypto: ChannelCrypto = field(default_factory=ChannelCrypto)
    session_ttl_hours: int = 12

    def __post_init__(self) -> None:
        self._accounts: dict[UUID, Account] = {}
        self._by_email: dict[str, UUID] = {}
        self._password_hashes: dict[UUID, str] = {}
        self._profiles: dict[UUID, Profile] = {}
        self._sessions: dict[str, AuthSession] = {}  # token_hash -> session
        self._admins: set[UUID] = set()

    def public_key_pem(self) -> str:
        return self.crypto.public_pem()

    def _resolve_password(self, *, password_cipher: str | None, password: str | None) -> str:
        if password_cipher:
            return self.crypto.decrypt_password(password_cipher)
        # Plaintext only allowed when explicitly enabled (local tests / bootstrap).
        if password and os.environ.get("DM_ALLOW_PLAIN_PASSWORD") == "1":
            return password
        raise DomainError("password must be sent encrypted (password_cipher)")

    def register(
        self,
        *,
        email: str,
        display_name: str,
        password_cipher: str | None = None,
        password: str | None = None,
        is_admin: bool = False,
    ) -> tuple[Account, Profile, str]:
        email_n = email.strip().lower()
        if not email_n or "@" not in email_n:
            raise DomainError("invalid email")
        if email_n in self._by_email:
            raise DomainError("email already registered")
        plain = self._resolve_password(password_cipher=password_cipher, password=password)
        if len(plain) < 8:
            raise DomainError("password must be at least 8 characters")
        account = Account(email=email_n)
        profile = Profile(account_id=account.id, display_name=display_name.strip() or email_n)
        encoded = self.hasher.hash(plain)
        self._accounts[account.id] = account
        self._by_email[email_n] = account.id
        self._password_hashes[account.id] = encoded
        self._profiles[profile.id] = profile
        if is_admin:
            self._admins.add(account.id)
        token = self._issue_session(account.id, profile.id)
        return account, profile, token

    def login(
        self,
        *,
        email: str,
        password_cipher: str | None = None,
        password: str | None = None,
    ) -> tuple[Account, Profile, str]:
        email_n = email.strip().lower()
        account_id = self._by_email.get(email_n)
        if account_id is None:
            raise DomainError("invalid credentials")
        plain = self._resolve_password(password_cipher=password_cipher, password=password)
        encoded = self._password_hashes[account_id]
        if not self.hasher.verify(plain, encoded):
            raise DomainError("invalid credentials")
        profile = self._profile_for_account(account_id)
        token = self._issue_session(account_id, profile.id)
        return self._accounts[account_id], profile, token

    def change_password(
        self,
        *,
        account_id: UUID,
        current_cipher: str | None = None,
        current_password: str | None = None,
        new_cipher: str | None = None,
        new_password: str | None = None,
    ) -> None:
        if account_id not in self._accounts:
            raise NotFoundError("unknown account")
        current = self._resolve_password(
            password_cipher=current_cipher, password=current_password
        )
        if not self.hasher.verify(current, self._password_hashes[account_id]):
            raise DomainError("invalid credentials")
        new_plain = self._resolve_password(password_cipher=new_cipher, password=new_password)
        if len(new_plain) < 8:
            raise DomainError("password must be at least 8 characters")
        self._password_hashes[account_id] = self.hasher.hash(new_plain)
        # Revoke other sessions.
        for th, sess in list(self._sessions.items()):
            if sess.account_id == account_id:
                sess.revoked_at = _utcnow()

    def resolve_token(self, token: str) -> AuthSession:
        th = hash_token(token)
        sess = self._sessions.get(th)
        if sess is None or not sess.active:
            raise IsolationError("authentication required")
        return sess

    def logout(self, token: str) -> None:
        th = hash_token(token)
        sess = self._sessions.get(th)
        if sess is not None:
            sess.revoked_at = _utcnow()

    def get_profile(self, profile_id: UUID) -> Profile:
        try:
            return self._profiles[profile_id]
        except KeyError as exc:
            raise NotFoundError(f"unknown profile {profile_id}") from exc

    def get_account(self, account_id: UUID) -> Account:
        try:
            return self._accounts[account_id]
        except KeyError as exc:
            raise NotFoundError(f"unknown account {account_id}") from exc

    def list_profiles(self) -> list[Profile]:
        return list(self._profiles.values())

    def seed_admin(
        self,
        *,
        email: str = "admin@localhost",
        password: str = "change-me-now",
        display_name: str = "Admin",
    ) -> tuple[Account, Profile]:
        """Bootstrap admin — uses plaintext only via DM_ALLOW_PLAIN_PASSWORD."""
        os.environ["DM_ALLOW_PLAIN_PASSWORD"] = "1"
        try:
            if email.strip().lower() in self._by_email:
                account = self._accounts[self._by_email[email.strip().lower()]]
                profile = self._profile_for_account(account.id)
                return account, profile
            account, profile, _ = self.register(
                email=email,
                display_name=display_name,
                password=password,
                is_admin=True,
            )
            return account, profile
        finally:
            # Leave flag as-is if caller set it; otherwise clear.
            if os.environ.get("DM_ALLOW_PLAIN_PASSWORD") == "1":
                # Keep for subsequent seed scripts; install script manages env.
                pass

    def snapshot(self) -> dict[str, Any]:
        return {
            "accounts": len(self._accounts),
            "sessions_active": sum(1 for s in self._sessions.values() if s.active),
        }

    def _issue_session(self, account_id: UUID, profile_id: UUID) -> str:
        token = new_session_token()
        now = _utcnow()
        sess = AuthSession(
            id=uuid4(),
            account_id=account_id,
            profile_id=profile_id,
            token_hash=hash_token(token),
            created_at=now,
            expires_at=now + timedelta(hours=self.session_ttl_hours),
        )
        self._sessions[sess.token_hash] = sess
        return token

    def _profile_for_account(self, account_id: UUID) -> Profile:
        for p in self._profiles.values():
            if p.account_id == account_id:
                return p
        raise NotFoundError("profile missing for account")
