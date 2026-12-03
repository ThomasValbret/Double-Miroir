"""Password hashing (scrypt) + application-level channel encryption for secrets.

Passwords never travel or rest in cleartext when TLS and/or ChannelCrypto are used.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass


@dataclass(frozen=True)
class PasswordHasher:
    """stdlib scrypt hasher — no plaintext storage."""

    n: int = 2**14
    r: int = 8
    p: int = 1
    dklen: int = 32

    def hash(self, password: str, *, salt: bytes | None = None) -> str:
        if not password:
            raise ValueError("password required")
        salt_b = salt or secrets.token_bytes(16)
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt_b,
            n=self.n,
            r=self.r,
            p=self.p,
            dklen=self.dklen,
        )
        return "scrypt${}${}${}${}${}".format(
            self.n,
            self.r,
            self.p,
            base64.urlsafe_b64encode(salt_b).decode("ascii"),
            base64.urlsafe_b64encode(digest).decode("ascii"),
        )

    def verify(self, password: str, encoded: str) -> bool:
        try:
            algo, n_s, r_s, p_s, salt_b64, dig_b64 = encoded.split("$", 5)
        except ValueError:
            return False
        if algo != "scrypt":
            return False
        try:
            salt = base64.urlsafe_b64decode(salt_b64.encode("ascii"))
            expected = base64.urlsafe_b64decode(dig_b64.encode("ascii"))
            digest = hashlib.scrypt(
                password.encode("utf-8"),
                salt=salt,
                n=int(n_s),
                r=int(r_s),
                p=int(p_s),
                dklen=len(expected),
            )
        except (ValueError, OSError):
            return False
        return hmac.compare_digest(digest, expected)


class ChannelCrypto:
    """Ephemeral RSA-OAEP envelope so passwords are not sent in clear over HTTP.

    When TLS is also enabled, this is defense-in-depth. Public key is safe to expose;
    private key stays in process memory.
    """

    def __init__(self) -> None:
        from cryptography.hazmat.primitives.asymmetric import rsa

        self._private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._public = self._private.public_key()

    def public_pem(self) -> str:
        from cryptography.hazmat.primitives import serialization

        return self._public.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("ascii")

    def decrypt_password(self, cipher_b64: str) -> str:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        raw = _b64decode_flexible(cipher_b64)
        # Prefer OAEP; fall back to PKCS1v15 (JSEncrypt default in the embedded UI).
        try:
            plain = self._private.decrypt(
                raw,
                padding.OAEP(
                    mgf=padding.MGF1(algorithm=hashes.SHA256()),
                    algorithm=hashes.SHA256(),
                    label=None,
                ),
            )
        except Exception:
            plain = self._private.decrypt(raw, padding.PKCS1v15())
        return plain.decode("utf-8")



    @staticmethod
    def encrypt_with_pem(public_pem: str, password: str) -> str:
        """Client-side helper (also used in tests)."""
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        pub = serialization.load_pem_public_key(public_pem.encode("ascii"))
        cipher = pub.encrypt(  # type: ignore[union-attr]
            password.encode("utf-8"),
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
        return base64.urlsafe_b64encode(cipher).decode("ascii")


def _b64decode_flexible(value: str) -> bytes:
    """Accept urlsafe or std base64 (JSEncrypt emits std)."""
    cleaned = (value or "").strip().replace("\n", "")
    pad = "=" * (-len(cleaned) % 4)
    try:
        return base64.urlsafe_b64decode(cleaned + pad)
    except Exception:
        return base64.b64decode(cleaned + pad)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()



def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def ensure_fernet_key() -> bytes:
    """Symmetric key for wrapping provider API keys at rest.

    Order: ``DM_FERNET_KEY`` env → durable file under ``DM_DATA_ROOT``
    (created once per instance) → ephemeral process key for demos without
    a data root. Never log the key value.
    """
    raw = os.environ.get("DM_FERNET_KEY", "").strip()
    if raw:
        return raw.encode("utf-8")

    data_root = os.environ.get("DM_DATA_ROOT", "").strip()
    if not data_root and os.environ.get("DATABASE_URL", "").strip():
        data_root = ".dm-data"
    if data_root:
        from pathlib import Path

        root = Path(data_root)
        root.mkdir(parents=True, exist_ok=True)
        key_path = root / "fernet.key"
        if key_path.is_file():
            stored = key_path.read_text(encoding="ascii").strip()
            if stored:
                return stored.encode("utf-8")
        generated = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
        # Restrictive perms when the OS supports them.
        key_path.write_text(generated + "\n", encoding="ascii")
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
        return generated.encode("utf-8")

    # Ephemeral process key for in-memory demos / unit tests (no durable store).
    return base64.urlsafe_b64encode(secrets.token_bytes(32))
