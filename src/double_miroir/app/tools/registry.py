"""Typed tool registry — schemas, risk, idempotence, approval flags."""

from __future__ import annotations

from typing import Any, Callable

from pydantic import BaseModel, Field

from double_miroir.domain.receipts import EffectClass


class ToolDefinition(BaseModel):
    name: str
    version: str = "0.1.0"
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    effect_class: EffectClass = EffectClass.READ
    requires_approval: bool = False
    idempotent: bool = True
    timeout_seconds: int = 30
    estimated_cost_usd: float = 0.0


Handler = Callable[[dict[str, Any]], dict[str, Any]]


class ToolRegistry:
    def __init__(self) -> None:
        self._defs: dict[str, ToolDefinition] = {}
        self._handlers: dict[str, Handler] = {}

    def register(self, definition: ToolDefinition, handler: Handler | None = None) -> None:
        self._defs[definition.name] = definition
        if handler is not None:
            self._handlers[definition.name] = handler

    def get(self, name: str) -> ToolDefinition:
        return self._defs[name]

    def list(self) -> list[ToolDefinition]:
        return list(self._defs.values())

    def invoke_stub(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Invoke a registered handler or return a stub observation."""
        if name in self._handlers:
            return self._handlers[name](payload)
        return {"ok": True, "stub": True, "tool": name, "echo": payload}
