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


def ensure_fernet_key(*, require_existing: bool = False, durable: bool = False) -> bytes:
    """Load or publish a complete private key without replacing a concurrent key.

    Existing ciphertext requires the original key, never a new random one.
    Preserve the historic deterministic derivation for explicitly configured
    non-Fernet environment values; on-disk keys must be valid Fernet keys.
    """
    from pathlib import Path
    import stat
    import tempfile
    from cryptography.fernet import Fernet

    raw = os.environ.get("DM_FERNET_KEY", "").strip()
    if raw:
        key = raw.encode("utf-8")
        try:
            Fernet(key)
        except (ValueError, TypeError):
            key = base64.urlsafe_b64encode(hashlib.sha256(key).digest())
        return key

    data_root = os.environ.get("DM_DATA_ROOT", "").strip()
    if not data_root and (durable or os.environ.get("DATABASE_URL", "").strip()):
        data_root = ".dm-data"
    if not data_root:
        if require_existing:
            raise RuntimeError("Original provider encryption key required")
        return base64.urlsafe_b64encode(secrets.token_bytes(32))

    root = Path(data_root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    key_path = root / "fernet.key"

    def read_key() -> bytes:
        if key_path.is_symlink():
            raise RuntimeError("Provider key must not be a symbolic link")
        fd = os.open(key_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) |
                     getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise RuntimeError("Provider key must be a regular file")
            if os.name == "posix":
                os.fchmod(stream.fileno(), 0o600)
            key = stream.read(4096).strip()
        try:
            Fernet(key)
        except (ValueError, TypeError):
            raise RuntimeError("Invalid provider encryption key; restore original") from None
        return key

    try:
        return read_key()
    except FileNotFoundError:
        if require_existing:
            raise RuntimeError("Original provider encryption key required") from None
    generated = Fernet.generate_key()
    fd, temp_name = tempfile.mkstemp(prefix=".fernet-", dir=root)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(generated + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        # Atomic no-clobber publication: the winner is always read back.
        # Hard links work on POSIX and NTFS. Unsupported filesystems fail
        # closed rather than replacing an already published key.
        try:
            os.link(temp_name, key_path)
        except FileExistsError:
            pass
        if os.name == "posix":
            directory = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return read_key()
    finally:
        os.unlink(temp_name)
