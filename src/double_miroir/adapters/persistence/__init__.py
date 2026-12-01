"""Persistence adapters — PostgreSQL real; object/vector stubs; workspace in-memory."""

from double_miroir.adapters.persistence.object_store import ObjectStoreStub
from double_miroir.adapters.persistence.postgres import Postgres, apply_migrations
from double_miroir.adapters.persistence.vector_store import VectorStoreStub
from double_miroir.adapters.persistence.workspace import WorkspaceStore

__all__ = [
    "ObjectStoreStub",
    "Postgres",
    "VectorStoreStub",
    "WorkspaceStore",
    "apply_migrations",
]
