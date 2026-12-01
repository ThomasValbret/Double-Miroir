"""Idempotent receipt ledger for side effects (stubs welcome)."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from double_miroir.domain.errors import IdempotencyConflictError
from double_miroir.domain.receipts import EffectClass, SideEffectReceipt


def request_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


class ReceiptLedger:
    """Recognize prior side effects by idempotency key."""

    def __init__(self) -> None:
        self._by_key: dict[str, SideEffectReceipt] = {}

    def begin(
        self,
        *,
        idempotency_key: str,
        tool_name: str,
        effect_class: EffectClass,
        payload: dict[str, Any],
        tool_version: str = "0",
    ) -> SideEffectReceipt:
        digest = request_hash(payload)
        existing = self._by_key.get(idempotency_key)
        if existing is not None:
            if existing.request_hash != digest:
                raise IdempotencyConflictError(
                    f"Idempotency key '{idempotency_key}' reused with different payload"
                )
            return existing.mark_duplicate()

        receipt = SideEffectReceipt(
            idempotency_key=idempotency_key,
            tool_name=tool_name,
            tool_version=tool_version,
            effect_class=effect_class,
            status="pending",
            request_hash=digest,
            payload=payload,
        )
        self._by_key[idempotency_key] = receipt
        return receipt

    def complete(
        self,
        idempotency_key: str,
        *,
        response: dict[str, Any] | None = None,
        provider_ref: str | None = None,
        failed: bool = False,
    ) -> SideEffectReceipt:
        receipt = self._by_key[idempotency_key]
        if receipt.status == "duplicate":
            return receipt
        resp_hash = request_hash(response or {})
        updated = receipt.model_copy(
            update={
                "status": "failed" if failed else "succeeded",
                "response_hash": resp_hash,
                "provider_ref": provider_ref,
            }
        )
        self._by_key[idempotency_key] = updated
        return updated

    def get(self, idempotency_key: str) -> SideEffectReceipt | None:
        return self._by_key.get(idempotency_key)
