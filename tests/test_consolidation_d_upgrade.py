"""Exercise the actual installer upgrade boundary; no real DB in these tests."""
import sys
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("psutil")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "installer"))
from manager_core import Manager, InstallError, file_hash
import upgrade


def bundle(path, sql="SELECT 1;"):
    with zipfile.ZipFile(path, "w") as archive:
        for name in ("pyproject.toml", "README.md", "src/double_miroir/cli.py",
                     "scripts/installer/managed_server.py"):
            archive.writestr(name, "fixture")
        archive.writestr("db/migrations/001_init.sql", sql)
        archive.writestr("db/migrations/002_next.sql", "SELECT 2;")
    return path


def installed(tmp_path, monkeypatch):
    m = Manager(tmp_path / "install", bundle=bundle(tmp_path / "new.zip"))
    with m.lock(create=True):
        m.initialize("127.0.0.1", 8443, "external", "postgresql://test:fixture@localhost/test")
    state = m.state
    state.update(installed=True, release="old", db_backend_locked=True, project_digest="old")
    m.save(state)
    old = m.path("project") / "db" / "migrations"
    old.mkdir(parents=True)
    (old / "001_init.sql").write_text("SELECT 1;")
    m.path("data").mkdir()
    (m.path("data") / "fernet.key").write_bytes(b"original-key")
    monkeypatch.setattr(m, "process", lambda: None)
    monkeypatch.setattr(m, "database", lambda **kw: "fixture")
    monkeypatch.setattr(m, "wait_database", lambda dsn: None)
    monkeypatch.setattr(m, "helper", lambda *a, **k: {"admin_count": 1})
    monkeypatch.setattr(m, "verify_key", lambda r: None)
    monkeypatch.setattr(upgrade, "database_identity", lambda *args: "a" * 64)
    monkeypatch.setattr(upgrade, "dump_database", lambda m, dsn, target: target.write_bytes(b"PGDMP-fixture"))
    return m


def test_upgrade_backup_then_resume_without_repeating_backup(tmp_path, monkeypatch):
    m = installed(tmp_path, monkeypatch)
    seen = []
    def fail(**kw):
        assert kw == {"rebuild": True, "_upgrade": True}
        assert not m.state["installed"]
        marker = m.state["upgrade"]
        seen.append(marker["backup"])
        upgrade.validate_backup(m.path(marker["backup"]), marker["manifest_sha256"])
        raise InstallError("interruption")
    monkeypatch.setattr(m, "install", fail)
    with m.lock(), pytest.raises(InstallError, match="interruption"):
        m.upgrade()
    assert m.state["upgrade"]["backup"] == seen[0]
    with pytest.raises(InstallError, match="incomplète"):
        m.start()
    original = m.bundle
    m.bundle = bundle(tmp_path / "wrong.zip", "SELECT 9;")
    with m.lock(), pytest.raises(InstallError, match="exactement"):
        m.upgrade()
    m.bundle = original
    monkeypatch.setattr(upgrade, "dump_database", lambda *a: pytest.fail("backup repeated"))
    monkeypatch.setattr(m, "install", lambda **kw: None)
    with m.lock():
        name = m.upgrade()
    assert name == seen[0] and m.state["installed"] and "upgrade" not in m.state
    assert (m.path(name) / "data" / "fernet.key").read_bytes() == b"original-key"
    assert (m.path("data") / "fernet.key").read_bytes() == b"original-key"


def test_modified_backup_refuses_resume(tmp_path, monkeypatch):
    m = installed(tmp_path, monkeypatch)
    def interrupted(**kw):
        raise InstallError("interrupt")
    monkeypatch.setattr(m, "install", interrupted)
    with m.lock(), pytest.raises(InstallError):
        m.upgrade()
    marker = m.state["upgrade"]
    (m.path(marker["backup"]) / "database.dump").write_bytes(b"PGDMP-tampered")
    monkeypatch.setattr(m, "install", lambda **kw: pytest.fail("modified backup"))
    with m.lock(), pytest.raises(InstallError, match="modifiée"):
        m.upgrade()
    assert not m.state["installed"]


def test_failed_backup_does_not_change_runtime_or_release(tmp_path, monkeypatch):
    m = installed(tmp_path, monkeypatch)
    def failed(*args):
        raise InstallError("dump failed")
    monkeypatch.setattr(upgrade, "dump_database", failed)
    monkeypatch.setattr(m, "install", lambda **kw: pytest.fail("runtime changed"))
    with m.lock(), pytest.raises(InstallError, match="dump failed"):
        m.upgrade()
    assert m.state["installed"] and m.state["release"] == "old" and "upgrade" not in m.state


def test_edited_historical_sql_refuses_before_backup(tmp_path, monkeypatch):
    m = installed(tmp_path, monkeypatch)
    m.bundle = bundle(tmp_path / "edited.zip", "SELECT 9;")
    monkeypatch.setattr(upgrade, "dump_database", lambda *a: pytest.fail("backup should not start"))
    with m.lock(), pytest.raises(InstallError, match="historique modifiée"):
        m.upgrade()
    assert m.state["release"] == "old"


def test_libpq_backup_environment_keeps_credentials_out_of_command():
    env = upgrade.libpq_env("postgresql://u:p%40ss@remote.example:5433/db%20name?sslmode=verify-full&sslrootcert=%2Ftmp%2Fca.pem", {})
    assert env["PGDATABASE"] == "db name"
    assert env["PGUSER"] == "u" and env["PGPASSWORD"] == "p@ss"
    assert env["PGHOST"] == "remote.example" and env["PGPORT"] == "5433"
    assert env["PGSSLMODE"] == "verify-full" and env["PGSSLROOTCERT"] == "/tmp/ca.pem"


def test_native_backup_environment_disables_gss_only_for_loopback():
    env=upgrade.libpq_env("postgresql://u:p@127.0.0.1:54500/postgres?gssencmode=disable",{})
    assert env["PGGSSENCMODE"]=="disable" and env["PGHOST"]=="127.0.0.1"
    external=upgrade.libpq_env("postgresql://u:p@remote.example/db?sslmode=verify-full",{})
    assert "PGGSSENCMODE" not in external and external["PGSSLMODE"]=="verify-full"
    with pytest.raises(InstallError,match="non autorisé"):
        upgrade.libpq_env("postgresql://u:p@remote.example/db?gssencmode=disable",{})
