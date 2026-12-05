"""Lot A key lifecycle: local file only, no database or provider calls."""
import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from cryptography.fernet import Fernet

from double_miroir.app.auth.crypto import ensure_fernet_key


@pytest.fixture
def key_root(tmp_path, monkeypatch):
    monkeypatch.delenv("DM_FERNET_KEY", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DM_DATA_ROOT", str(tmp_path))
    return tmp_path


def test_atomic_key_publication_concurrent(key_root):
    with ThreadPoolExecutor(max_workers=8) as pool:
        keys = list(pool.map(lambda _: ensure_fernet_key(), range(24)))
    assert len(set(keys)) == 1
    key_file = key_root / "fernet.key"
    assert key_file.read_bytes().strip() == keys[0]
    assert list(key_root.iterdir()) == [key_file]
    if os.name == "posix":
        assert key_file.stat().st_mode & 0o777 == 0o600
    cipher = Fernet(keys[0]).encrypt(b"fixture")
    assert Fernet(ensure_fernet_key(require_existing=True)).decrypt(cipher) == b"fixture"


def test_missing_original_never_generates_replacement(key_root):
    with pytest.raises(RuntimeError, match="Original"):
        ensure_fernet_key(require_existing=True)
    assert not (key_root / "fernet.key").exists()


def test_invalid_existing_key_is_not_rewritten(key_root):
    path = key_root / "fernet.key"
    path.write_bytes(b"invalid")
    with pytest.raises(RuntimeError, match="Invalid"):
        ensure_fernet_key()
    assert path.read_bytes() == b"invalid"


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink fixture")
def test_symlink_key_is_refused(key_root):
    other = key_root / "other"
    other.write_bytes(Fernet.generate_key())
    (key_root / "fernet.key").symlink_to(other)
    with pytest.raises(RuntimeError, match="symbolic link"):
        ensure_fernet_key()
    assert (key_root / "fernet.key").is_symlink()


def test_explicit_durable_without_environment(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("DM_DATA_ROOT", "DM_FERNET_KEY", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    key = ensure_fernet_key(durable=True)
    assert (tmp_path / ".dm-data" / "fernet.key").read_bytes().strip() == key
    assert ensure_fernet_key(durable=True, require_existing=True) == key


def test_legacy_explicit_env_secret_remains_compatible(monkeypatch, key_root):
    import base64
    import hashlib

    monkeypatch.setenv("DM_FERNET_KEY", "legacy-fixture-passphrase")
    expected = base64.urlsafe_b64encode(hashlib.sha256(b"legacy-fixture-passphrase").digest())
    assert ensure_fernet_key(require_existing=True) == expected
    assert not (key_root / "fernet.key").exists()
