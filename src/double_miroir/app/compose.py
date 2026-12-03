"""Compose ConversationService for `dm serve` / `dm seed-admin`.

When DATABASE_URL is set, auth, workspace chat tables, runs and the event
journal share the same PostgreSQL database (text chat does not need pgvector).
Otherwise process-local stores are used (tests / demos).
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
        return ConversationService(**kwargs)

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
    from double_miroir.adapters.persistence.object_store import LocalObjectStore
    from double_miroir.app.api_tokens import ApiTokenService
    from double_miroir.app.artifacts.manager import ArtifactManager
    from double_miroir.app.attachments import AttachmentService
    from double_miroir.app.connections.materialize import sync_connection_to_gateway
    from double_miroir.app.corpus import CorpusService

    pg = Postgres(dsn)
    store = PostgresChatStore(pg)
    memory_store = PostgresMemoryStore(pg)
    compaction_store = PostgresCompactionStore(pg)
    attachment_store = PostgresAttachmentStore(pg)
    data_root = Path(os.environ.get("DM_DATA_ROOT") or ".dm-data")
    object_store = LocalObjectStore(root=data_root / "objects")
    attachments = AttachmentService(
        store=attachment_store,
        object_store=object_store,
        root=data_root / "attachments",
    )
    artifact_store = PostgresArtifactStore(pg)
    artifacts = ArtifactManager(store=object_store, artifact_store=artifact_store)
    corpus = CorpusService(attachments=attachments)
    auth = AuthService(chat_store=store)
    api_tokens = ApiTokenService(store=PostgresApiTokenStore(pg))
    workspace = WorkspaceStore(chat_store=store)
    journal = EventJournal(store=PostgresJournalStore(store))
    orchestrator = RunOrchestrator(journal=journal, chat_store=store)
    connections = ConnectionService(store=PostgresConnectionStore(pg))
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
        "artifacts": artifacts,
    }
    if gateway is not None:
        kwargs["gateway"] = gateway
    svc = ConversationService(**kwargs)
    # Re-materialize durable connections into the gateway (A≠B aliases).
    for conn in connections.list(include_disabled=False):
        sync_connection_to_gateway(svc.gateway, connections, conn)
    return svc
