"""Pure distribution and migration-contract witnesses (no network or PG)."""
from pathlib import Path

import pytest

from double_miroir import resources
from double_miroir.adapters.persistence.migration_catalog import (
    load_migrations, compare_migrations, require_compatible,
)


def catalog(tmp_path):
    (tmp_path / "001_init.sql").write_text("SELECT 1;\n", encoding="utf-8")
    (tmp_path / "002_next.sql").write_text("SELECT 2;\n", encoding="utf-8")
    return load_migrations(tmp_path)


def test_empty_catalog(tmp_path):
    with pytest.raises(RuntimeError, match="No SQL migrations"):
        load_migrations(tmp_path)


@pytest.mark.parametrize("filename,body", [
    ("001_duplicate.sql", "SELECT 2;"),
    ("bad.sql", "SELECT 3;"),
    ("002_empty.sql", "  "),
    ("003_gap.sql", "SELECT 3;"),
])
def test_bad_catalog(tmp_path, filename, body):
    (tmp_path / "001_init.sql").write_text("SELECT 1;")
    (tmp_path / filename).write_text(body)
    with pytest.raises(RuntimeError):
        load_migrations(tmp_path)


def test_missing_initial(tmp_path):
    (tmp_path / "002_next.sql").write_text("SELECT 2;")
    with pytest.raises(RuntimeError, match="Missing or out-of-order"):
        load_migrations(tmp_path)


def test_legacy_rows_are_not_falsely_verified(tmp_path):
    first, second = catalog(tmp_path)
    report = compare_migrations([first, second], [(first.filename, None)])
    assert report["legacy_unverified"] == [first.filename]
    assert report["missing"] == [second.filename]
    assert not report["drift"]
    require_compatible(report)
    with pytest.raises(RuntimeError):
        require_compatible(report, current=True)


@pytest.mark.parametrize("kind", ["future", "drift", "hole"])
def test_unsafe_history_is_refused(tmp_path, kind):
    first, second = catalog(tmp_path)
    rows = {
        "future": [(first.filename, first.sha256), ("999_future.sql", "x")],
        "drift": [(first.filename, "not-the-sha")],
        "hole": [(second.filename, second.sha256)],
    }[kind]
    with pytest.raises(RuntimeError):
        require_compatible(compare_migrations([first, second], rows))


def test_exact_history_and_platform_newlines(tmp_path):
    first, second = catalog(tmp_path)
    (tmp_path / first.filename).write_bytes(b"SELECT 1;\r\n")
    actual = load_migrations(tmp_path)
    assert actual[0].sha256 == first.sha256
    require_compatible(compare_migrations(actual, [(m.filename, m.sha256) for m in actual]), current=True)


def test_wheel_resources_win_and_cwd_is_ignored(tmp_path, monkeypatch):
    pkg = tmp_path / "venv" / "site-packages" / "double_miroir"
    target = pkg / "_resources" / "db" / "migrations"
    target.mkdir(parents=True)
    foreign = tmp_path / "untrusted"
    (foreign / "db" / "migrations").mkdir(parents=True)
    monkeypatch.setattr(resources, "PACKAGE", pkg)
    monkeypatch.chdir(foreign)
    assert resources.resource_path("db/migrations") == target
    assert resources.resource_path("missing") == pkg / "_resources" / "missing"


def test_editable_only_uses_its_own_source(tmp_path, monkeypatch):
    pkg = tmp_path / "source" / "src" / "double_miroir"
    pkg.mkdir(parents=True)
    root = pkg.parent.parent
    (root / "pyproject.toml").write_text("[project]")
    monkeypatch.setattr(resources, "PACKAGE", pkg)
    assert resources.resource_path("db/migrations") == root / "db" / "migrations"


@pytest.mark.parametrize("relative", ["../secrets", "/tmp/secret", "C:/private", "\\rooted", "db\\migrations"])
def test_resource_path_refuses_escape(relative):
    with pytest.raises(ValueError):
        resources.resource_path(relative)
