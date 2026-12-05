"""Authorize + invoke tools with idempotent receipts.

Observation payloads are checked as untrusted and cannot escalate privileges.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any
from uuid import UUID, uuid4

from double_miroir.app.tools.policy import ToolPolicy
from double_miroir.app.tools.receipts import ReceiptLedger
from double_miroir.app.tools.registry import ToolRegistry
from double_miroir.app.tools.schema_validate import (
    SchemaValidationError,
    validate_against_schema,
)
from double_miroir.domain.entities import ToolInvocation
from double_miroir.domain.errors import PolicyDeniedError
from double_miroir.domain.permissions import assert_untrusted_payload
from double_miroir.domain.receipts import EffectClass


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
        allowed_tools: Collection[str] | None = None,
    ) -> ToolInvocation:
        key = idempotency_key or f"{tool_name}:{uuid4()}"
        # Represent malformed non-object inputs for receipts, but never dispatch them.
        original_payload = payload
        if not isinstance(payload, dict):
            payload = {"value": payload}
        if run_id is not None:
            guard=getattr(self,"execution_guard",None)
            if guard is not None:
                guard(run_id)
        try:
            definition = self.registry.get(tool_name)
        except KeyError:
            # Attest unknown-tool refusal (not in registry ⇒ not announced).
            receipt = self.ledger.begin(
                idempotency_key=key,
                tool_name=tool_name,
                effect_class=EffectClass.READ,
                payload=payload if isinstance(payload, dict) else {"value": payload},
                tool_version="0",
            )
            if receipt.status=="duplicate":
                prior=self.ledger.get(key)
                return ToolInvocation(run_id=run_id or uuid4(),tool_name=tool_name,tool_version="0",
                    input=payload,output={"ok":False,"untrusted":True,"duplicate":True,
                    "prior_status":prior.status if prior else "unknown"},idempotency_key=key,
                    receipt_id=receipt.id,untrusted_output=True)
            refused = {
                "ok": False,
                "untrusted": True,
                "refused": True,
                "error": f"Unknown tool '{tool_name}'",
                "reason": "unknown_tool",
                "announced": sorted(allowed_tools) if allowed_tools is not None else None,
            }
            completed = self.ledger.complete(key, response=refused, failed=True)
            invocation = ToolInvocation(
                run_id=run_id or uuid4(),
                tool_name=tool_name,
                tool_version="0",
                input=payload if isinstance(payload, dict) else {"value": payload},
                output=refused,
                untrusted_output=True,
                idempotency_key=key,
                receipt_id=completed.id,
            )
            self._invocations.append(invocation)
            return invocation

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
                "ok": bool(prior and prior.status=="succeeded"),
                "untrusted": True,
                "duplicate": True,
                "executed": False,
                "reconciliation_required": bool(prior and prior.status=="pending"),
                "tool": tool_name,
                "prior_status": prior.status if prior else "duplicate",
            }
            self._invocations.append(invocation)
            return invocation

        try:
            self.policy.authorize(tool_name, allowed=allowed_tools)
            scope_guard = getattr(self, "scope_guard", None)
        except PolicyDeniedError as exc:
            refused = {
                "ok": False,
                "untrusted": True,
                "refused": True,
                "error": str(exc),
                "reason": "not_in_announced_allowlist"
                if "not_in_announced_allowlist" in str(exc)
                else "policy_denied",
                "announced": sorted(allowed_tools) if allowed_tools is not None else None,
            }
            completed = self.ledger.complete(key, response=refused, failed=True)
            invocation.output = refused
            invocation.receipt_id = completed.id
            self._invocations.append(invocation)
            return invocation

        try:
            validate_against_schema(original_payload, definition.input_schema)
        except SchemaValidationError as exc:
            refused = {
                "ok": False,
                "untrusted": True,
                "refused": True,
                "error": str(exc),
                "reason": "schema_invalid",
            }
            completed = self.ledger.complete(key, response=refused, failed=True)
            invocation.output = refused
            invocation.receipt_id = completed.id
            self._invocations.append(invocation)
            return invocation

        try:
            # Authorization/schema work may have outlived ownership. Recheck
            # immediately before dispatch, after durable reservation.
            if run_id is not None and guard is not None:
                guard(run_id)
            if run_id is not None and scope_guard is not None:
                try:
                    scope_guard(run_id, definition, payload)
                except PolicyDeniedError as exc:
                    refused = {"ok": False, "untrusted": True, "refused": True,
                               "reason": "policy_denied", "error": str(exc)}
                    completed = self.ledger.complete(key, response=refused, failed=True)
                    invocation.output = refused
                    invocation.receipt_id = completed.id
                    return invocation
            raw = self.registry.invoke_stub(tool_name, payload)
            assert_untrusted_payload(raw if isinstance(raw, dict) else {"value": raw})
            if isinstance(raw, dict):
                raw = {**raw, "untrusted": True}
            else:
                raw = {"ok": True, "untrusted": True, "value": raw}
            if raw.get("ok") is not False and not raw.get("refused"):
                try:
                    validate_against_schema(raw, definition.output_schema)
                except SchemaValidationError:
                    invocation.output = {"ok": False, "untrusted": True,
                                         "reason": "output_schema_invalid",
                                         "reconciliation_required": definition.effect_class is not EffectClass.READ}
                    if definition.effect_class is EffectClass.READ:
                        completed = self.ledger.complete(key, response=invocation.output, failed=True)
                        invocation.receipt_id = completed.id
                    return invocation
            completed = self.ledger.complete(key, response=raw,
                failed=bool(raw.get("refused") or raw.get("ok") is False))
            invocation.output = raw
            invocation.receipt_id = completed.id
        except Exception as exc:
            # For a side effect, an exception can occur after dispatch. Keep
            # the reservation pending until an operator/provider reconciles it.
            if definition.effect_class is EffectClass.READ:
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
