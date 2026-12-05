"""Lot B: identity, embeddings and durable connector/corpus integration."""
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest

from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.app.connections import ConnectionService, SecretBox
from double_miroir.app.connections.materialize import connection_alias, sync_connection_to_gateway
from double_miroir.app.connectors.local_folder import LocalFolderConnector
from double_miroir.app.connectors.remote import RemoteConnectorHub
from double_miroir.app.embeddings.service import EmbeddingService
from double_miroir.domain.errors import DomainError, IsolationError, PolicyDeniedError


def test_reconcile_kind_alias_and_revocation():
    svc = ConnectionService()
    gateway = ProviderGateway(register_http=False)
    owner = uuid4()
    shared = svc.add(kind="openai", api_key="fixture-shared", models=["m1"])
    sync_connection_to_gateway(gateway, svc, shared)
    assert gateway.is_available("openai")
    private = svc.add(kind="openai", api_key="fixture-private", models=["m2"], profile_id=owner)
    sync_connection_to_gateway(gateway, svc, private)
    assert not gateway.is_available("openai")
    assert gateway.is_available(connection_alias(private.id))
    assert gateway.is_available(connection_alias(shared.id))
    with pytest.raises(DomainError, match="plusieurs"):
        svc.resolve_wire(provider="openai", profile_id=owner)
    disabled = svc.disable(shared.id)
    sync_connection_to_gateway(gateway, svc, disabled)
    assert not gateway.is_available("openai")
    assert not gateway.is_available(connection_alias(shared.id))
    with pytest.raises(DomainError, match="authorized"):
        svc.resolve_wire(provider="openai", profile_id=uuid4())
    with pytest.raises(DomainError, match="authorized"):
        svc.resolve_wire(provider=connection_alias(private.id), profile_id=uuid4())


def test_failed_materialization_removes_previous_transport(monkeypatch):
    from double_miroir.app.connections import materialize

    svc = ConnectionService()
    gateway = ProviderGateway(register_http=False)
    conn = svc.add(kind="openai", api_key="fixture", models=["m"])
    sync_connection_to_gateway(gateway, svc, conn)

    def fail(*args, **kwargs):
        raise ValueError("fixture secret must not appear")

    monkeypatch.setattr(materialize, "materialize_provider", fail)
    with pytest.raises(DomainError, match="transport unavailable"):
        sync_connection_to_gateway(gateway, svc, conn)
    assert not gateway.is_available("openai")
    assert not gateway.is_available(connection_alias(conn.id))


def test_store_list_observes_other_service_revocation():
    from double_miroir.adapters.persistence.connection_store import MemoryConnectionStore

    store, box = MemoryConnectionStore(), SecretBox()
    a = ConnectionService(store=store, box=box)
    b = ConnectionService(store=store, box=box)
    owner = uuid4()
    conn = a.add(kind="openai", api_key="fixture", profile_id=owner)
    assert b.resolve_wire(provider="openai", profile_id=owner)[0].id == conn.id
    a.disable(conn.id)
    with pytest.raises(DomainError, match="authorized"):
        b.resolve_wire(provider="openai", profile_id=owner)


def test_embedding_explicit_connection_revision_and_acl(monkeypatch):
    from double_miroir.app.embeddings import service as module

    owner = uuid4()
    connections = ConnectionService()
    a = connections.add(kind="openai-compatible", base_url="https://a.invalid/v1",
                        api_key="fixture-a", models=["chat-a"], profile_id=owner)
    b = connections.add(kind="openai-compatible", base_url="https://b.invalid/v1",
                        api_key="fixture-b", models=["chat-b"], profile_id=owner)
    calls = []
    real_client = httpx.Client

    def request(req):
        calls.append((str(req.url), req.headers["authorization"]))
        return httpx.Response(200, json={"data": [{"embedding": [1.0, 2.0]}]})

    monkeypatch.setattr(module.httpx, "Client",
                        lambda **kw: real_client(transport=httpx.MockTransport(request), **kw))
    svc = EmbeddingService(connections=connections, default_provider="local")
    text = "fixture-" + uuid4().hex
    assert svc.embed(text).provider == "local"
    with pytest.raises(IsolationError):
        svc.embed(text, connection_id=a.id, profile_id=uuid4(), model="embed")
    assert not calls
    first = svc.embed(text, connection_id=a.id, profile_id=owner, model="embed")
    assert svc.embed(text, connection_id=a.id, profile_id=owner, model="embed") == first
    second = svc.embed(text, connection_id=b.id, profile_id=owner, model="embed")
    assert first.space != second.space
    connections.renew_key(a.id, "fixture-a-new", actor=owner)
    third = svc.embed(text, connection_id=a.id, profile_id=owner, model="embed")
    assert third.space != first.space
    assert calls == [("https://a.invalid/v1/embeddings", "Bearer fixture-a"),
                     ("https://b.invalid/v1/embeddings", "Bearer fixture-b"),
                     ("https://a.invalid/v1/embeddings", "Bearer fixture-a-new")]
    connections.disable(a.id, actor=owner)
    with pytest.raises(DomainError):
        svc.embed(text, connection_id=a.id, profile_id=owner, model="embed")
    assert len(calls) == 3


def test_embedding_errors_not_cached_and_mistral_endpoint(monkeypatch):
    from double_miroir.app.embeddings import service as module

    monkeypatch.delenv("MISTRAL_EMBEDDING_MODEL", raising=False)
    owner = uuid4()
    connections = ConnectionService()
    conn = connections.add(kind="mistral", api_key="fixture-mistral", profile_id=owner)
    calls = []
    real_client = httpx.Client

    def request(req):
        calls.append(str(req.url))
        if len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": [{"embedding": [1.0, 2.0]}]})

    monkeypatch.setattr(module.httpx, "Client",
                        lambda **kw: real_client(transport=httpx.MockTransport(request), **kw))
    svc = EmbeddingService(connections=connections)
    with pytest.raises(DomainError, match="503"):
        svc.embed("retry", connection_id=conn.id, profile_id=owner)
    result = svc.embed("retry", connection_id=conn.id, profile_id=owner)
    assert result.model == "mistral-embed" and not result.stub
    assert calls == ["https://api.mistral.ai/v1/embeddings"] * 2


def test_local_root_and_failed_ingestion(tmp_path, monkeypatch):
    monkeypatch.setenv("DM_DATA_ROOT", str(tmp_path))
    monkeypatch.delenv("DM_LOCAL_FOLDER_ROOTS", raising=False)
    svc = LocalFolderConnector()
    owner = uuid4()
    root = tmp_path / "local-folders"
    (root / "a.txt").write_text("alpha")
    binding = svc.connect(actor=owner, profile_id=owner, root=str(root))
    with pytest.raises(RuntimeError, match="ingest"):
        svc.sync_bounded(binding.id, actor=owner,
                         consume=lambda *_: (_ for _ in ()).throw(RuntimeError("ingest")))
    assert svc.get(binding.id, actor=owner).sync_cursor == "0"
    result = svc.sync_bounded(binding.id, actor=owner)
    assert result.items[0]["metadata"]["changed"]
    assert not svc.sync_bounded(binding.id, actor=owner, cursor="0").items[0]["metadata"]["changed"]
    svc.allowed_roots = [str(tmp_path / "other")]
    with pytest.raises(PolicyDeniedError):
        svc.sync_bounded(binding.id, actor=owner, cursor="0")


def test_remote_failed_ingestion_and_mode_drift(monkeypatch):
    monkeypatch.delenv("NOTION_API_KEY", raising=False)
    monkeypatch.delenv("NOTION_PAGE_IDS", raising=False)
    svc = RemoteConnectorHub()
    owner = uuid4()
    session = svc.open_session(actor=owner, profile_id=owner, provider="notion")
    with pytest.raises(RuntimeError):
        svc.sync_session(session.id, actor=owner, limit=1,
                         consume=lambda *_: (_ for _ in ()).throw(RuntimeError("ingest")))
    assert svc.get_session(session.id, actor=owner).cursor == "0"
    assert svc.sync_session(session.id, actor=owner, limit=1)["session"]["cursor"] == "1"
    svc.notion.api_key = "fixture-mode-change"
    with pytest.raises(PolicyDeniedError, match="mode changed"):
        svc.sync_session(session.id, actor=owner)


@pytest.fixture
def pg_identity():
    from helpers_ci import require_database_url
    from double_miroir.adapters.persistence.postgres import Postgres
    from double_miroir.adapters.persistence.chat_store import PostgresChatStore
    from double_miroir.domain.entities import Account, Profile

    pg = Postgres(require_database_url())
    account = Account(email=f"lot-b-{uuid4().hex}@localhost")
    profile = Profile(account_id=account.id, display_name="Lot B fixture")
    PostgresChatStore(pg).create_auth_identity(account, profile, password_hash="fixture", is_admin=False)
    try:
        yield pg, profile.id
    finally:
        pg.execute("DELETE FROM media_artifacts WHERE profile_id=%s", (str(profile.id),))
        pg.execute("DELETE FROM corpus_index_entries WHERE profile_id=%s", (str(profile.id),))
        pg.execute("DELETE FROM provider_connections WHERE profile_id=%s", (str(profile.id),))
        pg.execute("DELETE FROM profiles WHERE id=%s", (str(profile.id),))
        pg.execute("DELETE FROM accounts WHERE id=%s", (str(account.id),))
        pg.close()


def test_pg_local_restart_rollback_and_cross_process_revocation(pg_identity, tmp_path):
    from double_miroir.adapters.persistence.connector_runtime_store import PostgresConnectorRuntimeStore
    from double_miroir.adapters.persistence.corpus_store import PostgresCorpusStore
    from double_miroir.adapters.persistence.postgres import Postgres
    from double_miroir.app.corpus.service import CorpusService

    pg, owner = pg_identity
    root = tmp_path / "folder"
    root.mkdir()
    (root / "a.txt").write_text("unique local marker")
    first = LocalFolderConnector(allowed_roots=[str(root)],
                                 state_store=PostgresConnectorRuntimeStore(pg, "local-folder"))
    corpus = CorpusService(store=PostgresCorpusStore(pg))
    binding = first.connect(actor=owner, profile_id=owner, root=str(root))

    def ingest(binding, receipt):
        return corpus.ingest_texts(actor=owner, profile_id=owner, project_id=None,
                                   items=receipt.items, source_kind="local")

    def fail_after_ingest(binding, receipt):
        ingest(binding, receipt)
        raise RuntimeError("abort transaction")

    def retrieve():
        return corpus.retrieve(actor=owner, profile_id=owner, project_id=None, query="marker")

    with pytest.raises(RuntimeError, match="abort"):
        first.sync_bounded(binding.id, actor=owner, consume=fail_after_ingest)
    assert first.get(binding.id, actor=owner).sync_cursor == "0"
    assert retrieve() == []
    first.sync_bounded(binding.id, actor=owner, consume=ingest)
    assert len(retrieve()) == 1
    second_pg = Postgres(pg.dsn)
    try:
        second = LocalFolderConnector(allowed_roots=[str(root)],
                         state_store=PostgresConnectorRuntimeStore(second_pg, "local-folder"))
        assert second.get(binding.id, actor=owner).sync_cursor == "1"
        assert not second.sync_bounded(binding.id, actor=owner, cursor="0").items[0]["metadata"]["changed"]
        with pytest.raises(IsolationError):
            second.get(binding.id, actor=uuid4())
        corpus2 = CorpusService(store=PostgresCorpusStore(second_pg))
        second.revoke(binding.id, actor=owner,
                      consume=lambda b: corpus2.revoke_source(actor=owner, profile_id=owner,
                                                                source_id=str(b.id), match_prefix=True))
        assert retrieve() == []
        with pytest.raises(PolicyDeniedError):
            first.sync_bounded(binding.id, actor=owner)
    finally:
        second_pg.close()


def test_pg_remote_cursor_and_revocation_survive_recomposition(pg_identity, monkeypatch):
    from double_miroir.adapters.persistence.connector_runtime_store import PostgresConnectorRuntimeStore
    from double_miroir.adapters.persistence.postgres import Postgres

    monkeypatch.delenv("NOTION_API_KEY", raising=False)
    monkeypatch.delenv("NOTION_PAGE_IDS", raising=False)
    pg, owner = pg_identity
    a = RemoteConnectorHub(state_store=PostgresConnectorRuntimeStore(pg, "remote-session"))
    session = a.open_session(actor=owner, profile_id=owner, provider="notion")
    assert a.sync_session(session.id, actor=owner, limit=1)["session"]["cursor"] == "1"
    second_pg = Postgres(pg.dsn)
    try:
        b = RemoteConnectorHub(state_store=PostgresConnectorRuntimeStore(second_pg, "remote-session"))
        assert [x.id for x in b.list_sessions(actor=owner)] == [session.id]
        assert b.sync_session(session.id, actor=owner, limit=1)["documents"][0]["id"] == "fixture-page-beta"
        b.revoke_session(session.id, actor=owner)
        assert a.get_session(session.id, actor=owner).status == "revoked"
        with pytest.raises(PolicyDeniedError):
            a.sync_session(session.id, actor=owner)
    finally:
        second_pg.close()


def test_pg_media_metadata_and_bytes_survive_restart(pg_identity, tmp_path):
    from double_miroir.adapters.persistence.media_store import PostgresMediaStore
    from double_miroir.adapters.persistence.object_store import LocalObjectStore
    from double_miroir.app.multimodal.service import MultimodalService

    pg, owner = pg_identity
    store = LocalObjectStore(root=tmp_path)
    a = MultimodalService(media_store=PostgresMediaStore(pg), object_store=store)
    result = a.generate_image("fixture preview", actor=owner)
    identity = UUID(result["media"]["id"])
    b = MultimodalService(media_store=PostgresMediaStore(pg),
                         object_store=LocalObjectStore(root=tmp_path))
    artifact = b.get_media(identity, actor=owner)
    assert artifact.metadata["stub"] is True
    assert store.get(artifact.content_ref.split("://", 1)[1]).startswith(b"STUB_PNG")
    with pytest.raises(IsolationError):
        b.get_media(identity, actor=uuid4())
