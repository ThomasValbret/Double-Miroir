"""Authorize + invoke tools with idempotent receipts.

Observation payloads are checked as untrusted and cannot escalate privileges.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from double_miroir.app.tools.policy import ToolPolicy
from double_miroir.app.tools.receipts import ReceiptLedger
from double_miroir.app.tools.registry import ToolRegistry
from double_miroir.domain.entities import ToolInvocation
from double_miroir.domain.permissions import assert_untrusted_payload


class ToolInvoker:
    """Policy gate → registry handler → receipt ledger."""

    def __init__(
        self,
        registry: ToolRegistry,
        policy: ToolPolicy,
        ledger: ReceiptLedger,
    ) -> None:
        self.registry = registry
        self.policy = policy
        self.ledger = ledger
        self._invocations: list[ToolInvocation] = []

    def invoke(
        self,
        tool_name: str,
        payload: dict[str, Any],
        *,
        run_id: UUID | None = None,
        idempotency_key: str | None = None,
    ) -> ToolInvocation:
        definition = self.policy.authorize(tool_name)
        key = idempotency_key or f"{tool_name}:{uuid4()}"
        receipt = self.ledger.begin(
            idempotency_key=key,
            tool_name=definition.name,
            effect_class=definition.effect_class,
            payload=payload,
            tool_version=definition.version,
        )

        invocation = ToolInvocation(
            run_id=run_id or uuid4(),
            tool_name=definition.name,
            tool_version=definition.version,
            input=payload,
            untrusted_output=True,
            idempotency_key=key,
            receipt_id=receipt.id,
        )

        if receipt.status == "duplicate":
            # Replay prior response from ledger payload if present.
            prior = self.ledger.get(key)
            invocation.output = {
                "ok": True,
                "untrusted": True,
                "duplicate": True,
                "tool": tool_name,
                "prior_status": prior.status if prior else "duplicate",
            }
            self._invocations.append(invocation)
            return invocation

        try:
            raw = self.registry.invoke_stub(tool_name, payload)
            assert_untrusted_payload(raw if isinstance(raw, dict) else {"value": raw})
            if isinstance(raw, dict):
                raw = {**raw, "untrusted": True}
            else:
                raw = {"ok": True, "untrusted": True, "value": raw}
            completed = self.ledger.complete(key, response=raw)
            invocation.output = raw
            invocation.receipt_id = completed.id
        except Exception as exc:
            self.ledger.complete(key, response={"error": str(exc)}, failed=True)
            invocation.output = {"ok": False, "untrusted": True, "error": str(exc)}
            raise
        finally:
            self._invocations.append(invocation)

        return invocation

    def list_invocations(self, *, run_id: UUID | None = None) -> list[ToolInvocation]:
        if run_id is None:
            return list(self._invocations)
        return [i for i in self._invocations if i.run_id == run_id]
