"""Real PostgreSQL transaction witnesses in an isolated schema."""
from uuid import uuid4

import pytest

from helpers_ci import require_database_url
from double_miroir.adapters.persistence import postgres


def test_pg_upgrade_batch_rollback_and_checksum_drift(tmp_path, monkeypatch):
    import psycopg
    from psycopg.conninfo import make_conninfo

    base = require_database_url()
    schema = "dm_upgrade_" + uuid4().hex
    with psycopg.connect(base, autocommit=True) as conn:
        conn.execute("CREATE SCHEMA " + schema)
        dsn = make_conninfo(base, options="-c search_path=" + schema)
        try:
            first = tmp_path / "001_init.sql"
            second = tmp_path / "002_next.sql"
            first.write_text("CREATE TABLE witness (n integer); INSERT INTO witness VALUES (42);")
            second.write_text("SELECT broken_column FROM witness;")
            monkeypatch.setattr(postgres, "MIGRATIONS_DIR", tmp_path)
            with pytest.raises(psycopg.Error):
                postgres.apply_migrations(dsn)
            pg = postgres.Postgres(dsn)
            try:
                assert pg.fetchall("SELECT to_regclass('witness'),to_regclass('schema_migrations')") == [(None, None)]
            finally:
                pg.close()
            second.write_text("ALTER TABLE witness ADD COLUMN label text DEFAULT 'kept';")
            assert postgres.apply_migrations(dsn) == [first.name, second.name]
            assert postgres.apply_migrations(dsn) == []
            pg = postgres.Postgres(dsn)
            try:
                assert pg.fetchall("SELECT n,label FROM witness") == [(42, "kept")]
                assert not postgres.migration_status(pg)["legacy_unverified"]
                first.write_text("SELECT 1;")
                assert postgres.migration_status(pg)["drift"] == [first.name]
                with pytest.raises(RuntimeError, match="Incompatible"):
                    postgres.apply_migrations(dsn)
                assert pg.fetchall("SELECT n,label FROM witness") == [(42, "kept")]
            finally:
                pg.close()
        finally:
            conn.execute("DROP SCHEMA " + schema + " CASCADE")
