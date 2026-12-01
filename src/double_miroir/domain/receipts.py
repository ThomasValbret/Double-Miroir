"""Idempotency and side-effect receipts.

External side effects must carry an idempotency key and a receipt so a lost
provider response can still be reconciled without double execution.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, Field


class EffectClass(StrEnum):
    """Classification of tool / action effects."""

    READ = "read"
    WRITE_REVERSIBLE = "write_reversible"
    WRITE_EXTERNAL = "write_external"
    SENSITIVE = "sensitive"


class SideEffectReceipt(BaseModel):
    """Proof that a side effect was attempted or completed."""

    id: UUID = Field(default_factory=uuid4)
    idempotency_key: str
    tool_name: str
    tool_version: str = "0"
    effect_class: EffectClass
    status: str  # pending | succeeded | failed | duplicate
    request_hash: str
    response_hash: str | None = None
    provider_ref: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    payload: dict[str, Any] = Field(default_factory=dict)

    def mark_duplicate(self) -> SideEffectReceipt:
        return self.model_copy(update={"status": "duplicate"})
