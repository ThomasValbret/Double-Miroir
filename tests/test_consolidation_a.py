"""Lot A: negative ACL, non-destructive bootstrap and real PG recovery."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http import create_app
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.app.auth.crypto import ChannelCrypto
from double_miroir.app.auth.service import AuthService
from double_miroir.app.connections import ConnectionService
from double_miroir.app.conversation import ConversationService
from double_miroir.domain.errors import DomainError


def cipher(auth, password):
    return ChannelCrypto.encrypt_with_pem(auth.public_key_pem(), password)


def test_seed_preserves_password_profile_and_plaintext_policy(monkeypatch):
    monkeypatch.setenv("DM_ALLOW_PLAIN_PASSWORD", "0")
    auth = AuthService()
    account, profile = auth.seed_admin(email="owner@localhost", password="old-password-123",
                                       display_name="Original")
    old_hash = auth._password_hashes[account.id]
    a2, p2 = auth.seed_admin(email=account.email, password="another-password",
                             display_name="Changed")
    assert (a2.id, p2.id, p2.display_name) == (account.id, profile.id, "Original")
    assert auth._password_hashes[account.id] == old_hash
    assert auth.login(email=account.email, password_cipher=cipher(auth, "old-password-123"))[0].id == account.id
    with pytest.raises(DomainError):
        auth.login(email=account.email, password_cipher=cipher(auth, "another-password"))
    with pytest.raises(DomainError):
        auth.login(email=account.email, password="old-password-123")


def test_seed_cannot_elevate_existing_user(monkeypatch):
    monkeypatch.setenv("DM_ALLOW_PLAIN_PASSWORD", "0")
    auth = AuthService()
    acct, _, _ = auth.register(email="user@localhost", display_name="User",
                               password_cipher=cipher(auth, "regular-password"))
    with pytest.raises(DomainError, match="not an administrator"):
        auth.seed_admin(email=acct.email, password="other-password")
    assert acct.id not in auth._admins


def test_durable_registry_read_failure_not_swallowed():
    class BrokenStore:
        def list_all(self):
            raise OSError("fixture database unavailable")

    with pytest.raises(OSError):
        ConnectionService(store=BrokenStore())


def test_probe_and_catalog_authorize_before_materializing(monkeypatch, tmp_path):
    import double_miroir.app.connections.materialize as materialize

    monkeypatch.setenv("DM_ALLOW_PLAIN_PASSWORD", "1")
    monkeypatch.setenv("DM_DATA_ROOT", str(tmp_path))
    gateway = ProviderGateway(register_http=False)
    svc = ConversationService(gateway=gateway, connections=ConnectionService())
    _, owner, owner_token = svc.auth.register(email="a@localhost", display_name="A",
                                              password="test-password")
    _, other, other_token = svc.auth.register(email="b@localhost", display_name="B",
                                              password="test-password")
    conn = svc.connections.add(kind="openai-compatible", label="owner-only",
                               models=["private-model"], base_url="https://fixture.invalid/v1",
                               api_key="fixture-only", profile_id=owner.id)
    calls = []

    def fixture_materialize(connections, requested, *, model=""):
        calls.append(requested.id)
        return MockAlphaProvider()

    monkeypatch.setattr(materialize, "materialize_provider", fixture_materialize)
    client = TestClient(create_app(svc))
    payload = {"connection_id": str(conn.id), "model": "private-model"}
    headers_a = {"Authorization": f"Bearer {owner_token}"}
    headers_b = {"Authorization": f"Bearer {other_token}"}
    assert client.post("/providers/test", json=payload).status_code == 401
    assert client.get("/providers").status_code == 401
    assert client.post("/providers/test", json=payload, headers=headers_b).status_code == 403
    assert client.post("/providers/test", json={"provider": "openai-compatible"},
                       headers=headers_b).status_code == 400
    assert client.post("/providers/test", json={"connection_id": "bad-uuid"},
                       headers=headers_a).status_code == 400
    catalog = client.get("/providers", headers=headers_b)
    assert catalog.status_code == 200
    assert str(conn.id) not in catalog.text and "private-model" not in catalog.text
    assert calls == [] and svc.call_port.records() == []
    good = client.post("/providers/test", json=payload, headers=headers_a)
    assert good.status_code == 200, good.text
    assert calls == [conn.id]
    assert [r.phase for r in svc.call_port.records()] == ["settings.provider_probe"]
    svc.connections.disable(conn.id, actor=owner.id)
    assert client.post("/providers/test", json=payload, headers=headers_a).status_code == 400
    assert calls == [conn.id]


def test_probe_budget_bounds_repeated_calls(monkeypatch, tmp_path):
    monkeypatch.setenv("DM_ALLOW_PLAIN_PASSWORD", "1")
    monkeypatch.setenv("DM_DATA_ROOT", str(tmp_path))
    svc = ConversationService(gateway=ProviderGateway(register_http=False),
                              connections=ConnectionService())
    _, _, token = svc.auth.register(email="probe@localhost", display_name="P",
                                    password="test-password")
    client = TestClient(create_app(svc))
    headers = {"Authorization": f"Bearer {token}"}
    for _ in range(5):
        assert client.post("/providers/test", headers=headers,
                           json={"provider": "mock-alpha"}).status_code == 200
    assert client.post("/providers/test", headers=headers,
                       json={"provider": "mock-alpha"}).status_code == 429
    assert len(svc.call_port.records()) == 5


def test_pg_connection_recovers_after_failed_statements():
    from helpers_ci import require_database_url
    from double_miroir.adapters.persistence.postgres import Postgres
    from psycopg.errors import DivisionByZero

    pg = Postgres(require_database_url())
    try:
        with pytest.raises(DivisionByZero):
            pg.execute("SELECT 1/0")
        assert pg.fetchall("SELECT 42") == [(42,)]
        with pytest.raises(DivisionByZero):
            pg.fetchall("SELECT 1/0")
        pg.execute("CREATE TEMP TABLE lot_a_recovery (n int)")
        pg.execute("INSERT INTO lot_a_recovery VALUES (7)")
        assert pg.fetchall("SELECT n FROM lot_a_recovery") == [(7,)]
    finally:
        pg.close()


def test_pg_concurrent_registration_cannot_overwrite_existing_account():
    from helpers_ci import require_database_url
    from double_miroir.adapters.persistence.postgres import Postgres
    from double_miroir.adapters.persistence.chat_store import PostgresChatStore
    from double_miroir.domain.entities import Account, Profile

    dsn = require_database_url()
    email = f"lot-a-{uuid4().hex}@localhost"
    barrier = Barrier(2)

    def contender(tag):
        pg = Postgres(dsn)
        try:
            store = PostgresChatStore(pg)
            account = Account(email=email)
            profile = Profile(account_id=account.id, display_name=tag)
            barrier.wait(timeout=15)
            try:
                store.create_auth_identity(account, profile, password_hash=tag, is_admin=False)
                return tag
            except DomainError:
                return None
        finally:
            pg.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = list(pool.map(contender, ["fixture-a", "fixture-b"]))
    assert len([x for x in winners if x]) == 1
    pg = Postgres(dsn)
    try:
        store = PostgresChatStore(pg)
        account, password_hash, admin = store.get_account_by_email(email)
        assert password_hash in winners and not admin
        assert store.get_profile_for_account(account.id).display_name == password_hash
    finally:
        pg.close()


def test_stale_probe_cannot_qualify_rotated_connection():
    from double_miroir.adapters.persistence.connection_store import MemoryConnectionStore
    from double_miroir.app.connections.service import SecretBox

    store = MemoryConnectionStore()
    box = SecretBox()
    first = ConnectionService(store=store, box=box)
    other = ConnectionService(store=store, box=box)
    conn = first.add(kind="openai", api_key="fixture-old", models=["fixture-model"])
    old_revision = conn.revision
    other.renew_key(conn.id, "fixture-new")
    with pytest.raises(DomainError, match="changed"):
        first.reveal_secret(conn.id, expected_revision=old_revision)
    with pytest.raises(DomainError, match="changed"):
        first.mark_inference(conn.id, ok=True, expected_revision=old_revision)
    assert first.reveal_secret(conn.id) == "fixture-new"
    assert not first.get(conn.id).inference_ok


def test_pg_probe_update_cannot_restore_revoked_connection():
    from helpers_ci import require_database_url
    from double_miroir.adapters.persistence.postgres import Postgres
    from double_miroir.adapters.persistence.connection_store import PostgresConnectionStore
    from double_miroir.app.connections.service import SecretBox

    pg = Postgres(require_database_url())
    store = PostgresConnectionStore(pg)
    box = SecretBox()
    svc = ConnectionService(store=store, box=box)
    conn = svc.add(kind="openai", api_key="fixture", models=["fixture-model"])
    revision = conn.revision
    try:
        # Keep a detached pre-revocation result (as if an HTTP probe were in flight).
        stale = store.get(conn.id)
        svc.disable(conn.id)
        stale.inference_ok = True
        assert not store.record_probe(stale, expected_revision=revision)
        current = store.get(conn.id)
        assert not current.enabled and not current.inference_ok
        assert current.revision > revision
    finally:
        store.delete(conn.id)
        pg.close()


def test_missing_migration_resources_is_an_error(tmp_path, monkeypatch):
    from double_miroir.adapters.persistence import postgres

    monkeypatch.setattr(postgres, "MIGRATIONS_DIR", tmp_path)
    with pytest.raises(RuntimeError, match="No SQL migrations"):
        postgres.apply_migrations("unused")
