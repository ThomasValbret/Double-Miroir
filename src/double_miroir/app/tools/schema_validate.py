"""Offline Draft 2020-12 JSON Schema validation for tool contracts."""
from __future__ import annotations

import json
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError, ValidationError
from referencing import Registry


class SchemaValidationError(ValueError):
    """Invalid tool contract or payload (never include the payload in errors)."""


def _check_refs(node: Any) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in {"$ref", "$dynamicRef"}:
                if not isinstance(value, str) or not value.startswith("#"):
                    raise SchemaValidationError("External schema references are forbidden")
            elif key == "$schema" and value != "https://json-schema.org/draft/2020-12/schema":
                raise SchemaValidationError("Only Draft 2020-12 is supported")
            elif key in {"default", "examples", "const", "enum"}:
                continue
            else:
                _check_refs(value)
    elif isinstance(node, list):
        for value in node:
            _check_refs(value)


def validate_schema(schema: dict[str, Any]) -> None:
    if not isinstance(schema, dict):
        raise SchemaValidationError("Tool schema must be an object")
    _check_refs(schema)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise SchemaValidationError("Invalid tool schema") from exc


def _json_value(value: Any) -> None:
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise SchemaValidationError("Non-string JSON object key")
        for item in value.values():
            _json_value(item)
    elif isinstance(value, list):
        for item in value:
            _json_value(item)
    elif value is not None and type(value) not in {str, int, float, bool}:
        raise SchemaValidationError("Non-JSON value")


def validate_against_schema(payload: dict[str, Any], schema: dict[str, Any] | None) -> None:
    if not isinstance(payload, dict):
        raise SchemaValidationError("payload must be an object")
    try:
        _json_value(payload)
        json.dumps(payload, allow_nan=False)
    except (ValueError, TypeError, RecursionError) as exc:
        raise SchemaValidationError("Payload is not finite JSON") from exc
    schema = schema if schema is not None else {}
    validate_schema(schema)
    try:
        # Empty registry: no network or filesystem resolution.
        Draft202012Validator(schema, registry=Registry(), format_checker=FormatChecker()).validate(payload)
    except ValidationError as exc:
        path = "/".join(str(part) for part in exc.absolute_path)
        raise SchemaValidationError(f"Schema constraint {exc.validator} failed at /{path}") from exc
    except Exception as exc:
        raise SchemaValidationError("Tool schema reference or validation unavailable") from exc
