"""Compose ConversationService for `dm serve` / `dm seed-admin`.

When DATABASE_URL is set, auth, workspace chat tables, runs, the event
journal, project sources and the corpus index share the same PostgreSQL
database (text chat does not need pgvector).
Otherwise process-local volatile stores are used (tests / demos).
"""

from __future__ import annotations

import os
from typing import Any

from double_miroir.app.conversation.service import ConversationService


def compose_service(
    *,
    database_url: str | None = None,
    gateway: Any | None = None,
) -> ConversationService:
    dsn = database_url if database_url is not None else os.environ.get("DATABASE_URL")
    if not dsn:
        kwargs: dict[str, Any] = {}
        if gateway is not None:
            kwargs["gateway"] = gateway
        svc = ConversationService(**kwargs)
        # Explicit volatility: no DATABASE_URL ⇒ process-local stores only.
        svc.persistence = {
            "mode": "volatile",
            "database": False,
            "project_sources": "memory",
            "corpus": "memory",
            "note": "Sans DATABASE_URL les sources et l'index corpus sont volatils.",
        }
        return svc

    from double_miroir.adapters.persistence.chat_store import PostgresChatStore
    from double_miroir.adapters.persistence.compaction_store import PostgresCompactionStore
    from double_miroir.adapters.persistence.memory_store import PostgresMemoryStore
    from double_miroir.adapters.persistence.postgres import Postgres
    from double_miroir.adapters.persistence.workspace import WorkspaceStore
    from double_miroir.app.auth import AuthService
    from double_miroir.app.connections import ConnectionService
    from double_miroir.app.memory.service import MemoryService
    from double_miroir.app.run.journal import EventJournal, PostgresJournalStore
    from double_miroir.app.run.orchestrator import RunOrchestrator

    from pathlib import Path

    from double_miroir.adapters.persistence.api_token_store import PostgresApiTokenStore
    from double_miroir.adapters.persistence.artifact_store import PostgresArtifactStore
    from double_miroir.adapters.persistence.attachment_store import PostgresAttachmentStore
    from double_miroir.adapters.persistence.connection_store import PostgresConnectionStore
    from double_miroir.adapters.persistence.connector_runtime_store import PostgresConnectorRuntimeStore
    from double_miroir.app.connectors import LocalFolderConnector, RemoteConnectorHub
    from double_miroir.adapters.persistence.media_store import PostgresMediaStore
    from double_miroir.app.multimodal import MultimodalService
    from double_miroir.adapters.persistence.corpus_store import PostgresCorpusStore
    from double_miroir.adapters.persistence.research_store import PostgresEvidenceRegister, PostgresWorkerStore
    from double_miroir.app.tools.builtin import build_read_tool_stack
    from double_miroir.app.tools.receipts import PostgresReceiptLedger
    from double_miroir.adapters.persistence.object_store import LocalObjectStore
    from double_miroir.adapters.persistence.project_source_store import (
        PostgresProjectSourceStore,
    )
    from double_miroir.app.api_tokens import ApiTokenService
    from double_miroir.app.artifacts.manager import ArtifactManager
    from double_miroir.app.attachments import AttachmentService
    from double_miroir.app.connections.materialize import sync_connection_to_gateway
    from double_miroir.domain.errors import DomainError
    from double_miroir.app.corpus import CorpusService
    from double_miroir.app.projects import ProjectSourcesService

    pg = Postgres(dsn)
    store = PostgresChatStore(pg)
    memory_store = PostgresMemoryStore(pg)
    compaction_store = PostgresCompactionStore(pg)
    attachment_store = PostgresAttachmentStore(pg)
    project_source_store = PostgresProjectSourceStore(pg)
    corpus_store = PostgresCorpusStore(pg)
    data_root = Path(os.environ.get("DM_DATA_ROOT") or ".dm-data").expanduser().resolve()
    object_store = LocalObjectStore(root=data_root / "objects")
    attachments = AttachmentService(
        store=attachment_store,
        object_store=object_store,
        root=data_root / "attachments",
    )
    artifact_store = PostgresArtifactStore(pg)
    artifacts = ArtifactManager(store=object_store, artifact_store=artifact_store)
    corpus = CorpusService(attachments=attachments, store=corpus_store)
    project_sources = ProjectSourcesService(store=project_source_store)
    auth = AuthService(chat_store=store)
    api_tokens = ApiTokenService(store=PostgresApiTokenStore(pg))
    workspace = WorkspaceStore(chat_store=store)
    journal = EventJournal(store=PostgresJournalStore(store))
    orchestrator = RunOrchestrator(journal=journal, chat_store=store)
    from double_miroir.app.auth.crypto import ensure_fernet_key
    from double_miroir.app.connections.service import SecretBox

    connection_store = PostgresConnectionStore(pg)
    existing = connection_store.list_all()
    encrypted = [row for row in existing if row.api_key_sealed]
    # Explicit database_url is durable even when DATABASE_URL is not exported.
    box = SecretBox(key=ensure_fernet_key(require_existing=bool(encrypted), durable=True))
    for row in encrypted:
        # Validate all existing ciphertext (including disabled connections)
        # before bootstrap can write a new connection using a different key.
        box.open(row.api_key_sealed)
    connections = ConnectionService(store=connection_store, box=box)
    connections.bootstrap_from_env()
    kwargs = {
        "auth": auth,
        "api_tokens": api_tokens,
        "workspace": workspace,
        "orchestrator": orchestrator,
        "chat_store": store,
        "memory": MemoryService(store=memory_store),
        "connections": connections,
        "compaction_store": compaction_store,
        "attachments": attachments,
        "corpus": corpus,
        "project_sources": project_sources,
        "local_folders": LocalFolderConnector(data_root=data_root, state_store=PostgresConnectorRuntimeStore(pg, "local-folder")),
        "remote_connectors": RemoteConnectorHub(state_store=PostgresConnectorRuntimeStore(pg, "remote-session")),
        "multimodal": MultimodalService(media_store=PostgresMediaStore(pg), object_store=object_store),
        "artifacts": artifacts,
        "tools": build_read_tool_stack(evidence=PostgresEvidenceRegister(pg),
                                       workers=PostgresWorkerStore(pg),
                                       ledger=PostgresReceiptLedger(pg)),
    }
    if gateway is not None:
        kwargs["gateway"] = gateway
    svc = ConversationService(**kwargs)
    svc.persistence = {
        "mode": "postgres",
        "database": True,
        "project_sources": "postgres",
        "corpus": "postgres",
        "research": "postgres",
        "evidence": "postgres",
        "local_folders": "postgres",
        "remote_sessions": "postgres",
        "media_artifacts": "postgres+objects",
        "voice_sessions": "volatile",
        "legacy_oauth": "fixture-only",
        "data_root": str(data_root),
    }
    # Re-materialize durable connections into the gateway (A≠B aliases).
    kinds = {}
    for conn in connections.list():
        kinds.setdefault(conn.kind, conn)
    for conn in kinds.values():
        try:
            sync_connection_to_gateway(svc.gateway, connections, conn)
        except DomainError:
            # Keep the application repairable; reconciliation already removed
            # invalid transports and logged the reason without credentials.
            continue
    return svc
