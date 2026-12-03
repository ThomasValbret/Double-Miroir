"""Lightweight JSON-Schema subset validation for tool payloads (no hard jsonschema dep)."""

from __future__ import annotations

from typing import Any


class SchemaValidationError(ValueError):
    """Payload does not satisfy the tool input_schema."""


def validate_against_schema(payload: dict[str, Any], schema: dict[str, Any] | None) -> None:
    """Validate ``payload`` against a JSON-Schema object (required + types only).

    Unknown properties are allowed. Empty / missing schema ⇒ no-op.
    """
    if not schema or not isinstance(schema, dict):
        return
    if not isinstance(payload, dict):
        raise SchemaValidationError("payload must be an object")
    schema_type = schema.get("type")
    if schema_type and schema_type != "object":
        # Tools always pass objects; reject mismatched top-level types.
        raise SchemaValidationError(f"expected object, got schema type {schema_type}")
    required = schema.get("required") or []
    if isinstance(required, list):
        for key in required:
            if key not in payload:
                raise SchemaValidationError(f"missing required property '{key}'")
    props = schema.get("properties") or {}
    if not isinstance(props, dict):
        return
    for key, value in payload.items():
        if key not in props:
            continue
        prop = props[key]
        if not isinstance(prop, dict):
            continue
        expected = prop.get("type")
        if not expected:
            continue
        if not _type_matches(value, expected):
            raise SchemaValidationError(
                f"property '{key}' expected type {expected}, got {type(value).__name__}"
            )


def _type_matches(value: Any, expected: str | list[Any]) -> bool:
    if isinstance(expected, list):
        return any(_type_matches(value, item) for item in expected if isinstance(item, str))
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "null":
        return value is None
    return True
