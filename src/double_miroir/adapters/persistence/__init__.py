"""Persistence adapters — PostgreSQL real; object/vector stubs."""

from double_miroir.adapters.persistence.object_store import ObjectStoreStub
from double_miroir.adapters.persistence.postgres import Postgres, apply_migrations
from double_miroir.adapters.persistence.vector_store import VectorStoreStub

__all__ = ["ObjectStoreStub", "Postgres", "VectorStoreStub", "apply_migrations"]
