"""Idempotent receipt ledger for side effects (stubs welcome)."""

from __future__ import annotations

import hashlib
import json
from threading import RLock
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
        self._lock=RLock()

    def begin(
        self,
        *,
        idempotency_key: str,
        tool_name: str,
        effect_class: EffectClass,
        payload: dict[str, Any],
        tool_version: str = "0",
    ) -> SideEffectReceipt:
        with self._lock:
            return self._begin(idempotency_key=idempotency_key,tool_name=tool_name,
                effect_class=effect_class,payload=payload,tool_version=tool_version)

    def _begin(self, *, idempotency_key, tool_name, effect_class, payload, tool_version):
        digest = request_hash(payload)
        existing = self._by_key.get(idempotency_key)
        if existing is not None:
            if (existing.request_hash != digest or existing.tool_name!=tool_name
                    or existing.tool_version!=tool_version or existing.effect_class!=effect_class):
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
        with self._lock:
            return self._complete(idempotency_key,response=response,provider_ref=provider_ref,failed=failed)

    def _complete(self,idempotency_key,*,response=None,provider_ref=None,failed=False):
        receipt = self._by_key[idempotency_key]
        if receipt.status != "pending":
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


class PostgresReceiptLedger(ReceiptLedger):
    """Atomic reservations. Persist identity and hashes, not document payloads."""

    def __init__(self,pg):
        self.pg=pg

    def get(self,idempotency_key):
        rows=self.pg.fetchall("SELECT receipt FROM durable_tool_receipts WHERE idempotency_key=%s",
                              (idempotency_key,))
        return SideEffectReceipt.model_validate(rows[0][0]) if rows else None

    def begin(self,*,idempotency_key,tool_name,effect_class,payload,tool_version="0"):
        receipt=SideEffectReceipt(idempotency_key=idempotency_key,tool_name=tool_name,
            tool_version=tool_version,effect_class=effect_class,status="pending",
            request_hash=request_hash(payload),payload={})
        # The run ID is host-stamped in chat calls. Never create an invalid FK
        # for standalone tools or caller-supplied keys.
        run_id=None
        from uuid import UUID
        try:
            rid=UUID(str(idempotency_key).split(":",1)[0])
            if self.pg.fetchall("SELECT id FROM runs WHERE id=%s",(str(rid),)):
                run_id=str(rid)
        except (ValueError,TypeError):
            pass
        rows=self.pg.fetchall(
            "INSERT INTO durable_tool_receipts(idempotency_key,run_id,receipt) "
            "VALUES(%s,%s,%s::jsonb) ON CONFLICT(idempotency_key) DO NOTHING RETURNING idempotency_key",
            (idempotency_key,run_id,receipt.model_dump_json()))
        if rows:
            return receipt
        prior=self.get(idempotency_key)
        if (prior is None or prior.request_hash!=receipt.request_hash or prior.tool_name!=tool_name
                or prior.tool_version!=tool_version or prior.effect_class!=effect_class):
            raise IdempotencyConflictError("Idempotency key reused for a different operation")
        return prior.mark_duplicate()

    def complete(self,idempotency_key,*,response=None,provider_ref=None,failed=False):
        prior=self.get(idempotency_key)
        if prior is None:
            raise KeyError(idempotency_key)
        if prior.status!="pending":
            return prior
        updated=prior.model_copy(update={"status":"failed" if failed else "succeeded",
            "response_hash":request_hash(response or {}),"provider_ref":provider_ref})
        self.pg.fetchall(
            "UPDATE durable_tool_receipts SET receipt=%s::jsonb WHERE idempotency_key=%s "
            "AND receipt->>'status'='pending' RETURNING idempotency_key",
            (updated.model_dump_json(),idempotency_key))
        return self.get(idempotency_key)
