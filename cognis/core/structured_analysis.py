"""Bounded schemas and validated JSON for attachment analysis."""

from __future__ import annotations

import json
from itertools import islice
from typing import Any, cast

from jsonschema import Draft202012Validator, SchemaError

MAX_SCHEMA_BYTES = 16_384
MAX_RESULT_BYTES = 16_384
MAX_SCHEMA_DEPTH = 8
MAX_SCHEMA_PROPERTIES = 64
_KEYWORDS = {
    "type",
    "properties",
    "required",
    "enum",
    "items",
    "minimum",
    "maximum",
    "maxLength",
    "nullable",
    "description",
}
_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}


def analysis_schema(value: Any) -> dict[str, Any]:
    """Validate the supported subset and normalize nullable to JSON Schema."""
    if not isinstance(value, dict):
        raise ValueError("output_schema must be a JSON Schema object.")
    try:
        encoded = json.dumps(value, allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError) as exc:
        raise ValueError("output_schema must contain finite JSON values.") from exc
    if len(encoded) > MAX_SCHEMA_BYTES:
        raise ValueError(f"output_schema exceeds {MAX_SCHEMA_BYTES} bytes.")
    property_count = 0

    def visit(node: Any, depth: int) -> dict[str, Any]:
        nonlocal property_count
        if depth > MAX_SCHEMA_DEPTH:
            raise ValueError(f"output_schema exceeds depth {MAX_SCHEMA_DEPTH}.")
        if not isinstance(node, dict):
            raise ValueError("Every schema node must be an object.")
        if unknown := node.keys() - _KEYWORDS:
            raise ValueError(f"Unsupported output_schema keywords: {', '.join(sorted(unknown))}.")
        result = dict(node)
        types = node.get("type")
        if not (
            isinstance(types, str)
            and types in _TYPES
            or isinstance(types, list)
            and types
            and all(isinstance(t, str) and t in _TYPES for t in types)
        ):
            raise ValueError("Each output_schema node needs a supported type.")
        if "nullable" in node:
            nullable = result.pop("nullable")
            if not isinstance(nullable, bool):
                raise ValueError("nullable must be a boolean.")
            if nullable:
                result["type"] = list(
                    dict.fromkeys(([types] if isinstance(types, str) else types) + ["null"])
                )
        if "properties" in node:
            properties = node["properties"]
            if not isinstance(properties, dict):
                raise ValueError("properties must be an object.")
            property_count += len(properties)
            if property_count > MAX_SCHEMA_PROPERTIES:
                raise ValueError(f"output_schema exceeds {MAX_SCHEMA_PROPERTIES} total properties.")
            result["properties"] = {
                key: visit(child, depth + 1) for key, child in properties.items()
            }
        if "items" in node:
            result["items"] = visit(node["items"], depth + 1)
        return result

    schema = visit(value, 1)
    if schema["type"] != "object":
        raise ValueError("output_schema root type must be object.")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError(f"Invalid output_schema: {exc.message}") from exc
    return schema


def _accepts_null(node: dict[str, Any]) -> bool:
    types = node["type"]
    return "null" in ([types] if isinstance(types, str) else types) and (
        "enum" not in node or None in node["enum"]
    )


def strict_schema(schema: dict[str, Any]) -> dict[str, Any] | None:
    """Express a normalized schema for a strict response format, or None if it cannot be.

    Strict formats require every property and allow no others, so an optional
    property becomes nullable; validated_analysis drops those nulls again.
    """
    types = [schema["type"]] if isinstance(schema["type"], str) else schema["type"]
    # Strict formats do not document maxLength. The prompt states it and the
    # answer is still validated against the original schema.
    result = {key: value for key, value in schema.items() if key != "maxLength"}
    if "enum" in schema and ("object" in types or "array" in types):
        # Its listed values would lack the properties a strict format adds.
        return None
    if "object" in types:
        properties = schema.get("properties")
        required = schema.get("required", [])
        if not properties or set(required) - properties.keys():
            return None
        converted = {}
        for name, child in properties.items():
            node = strict_schema(child)
            if node is None:
                return None
            if name not in required and not _accepts_null(child):
                child_types = [node["type"]] if isinstance(node["type"], str) else node["type"]
                node["type"] = list(dict.fromkeys([*child_types, "null"]))
                if "enum" in node:
                    node["enum"] = [*node["enum"], None]
            converted[name] = node
        result.update(properties=converted, required=list(converted), additionalProperties=False)
    if "array" in types:
        items = strict_schema(schema["items"]) if "items" in schema else None
        if items is None:
            return None
        result["items"] = items
    return result


def _without_absent(value: Any, schema: dict[str, Any]) -> Any:
    """Drop nulls that stand for an absent optional property."""
    if isinstance(value, list) and "items" in schema:
        return [_without_absent(item, schema["items"]) for item in value]
    if not isinstance(value, dict):
        return value
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    return {
        key: _without_absent(item, properties[key]) if key in properties else item
        for key, item in value.items()
        if item is not None
        or key in required
        or key not in properties
        or _accepts_null(properties[key])
    }


def answer_shape(text: str, schema: dict[str, Any]) -> dict[str, Any]:
    """Describe an invalid answer for the log, without its keys or values."""
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return {"root_type": "not_json"}
    if not isinstance(value, dict):
        return {"root_type": type(value).__name__}
    required = set(schema.get("required", []))
    return {
        "root_type": "object",
        "root_keys": len(value),
        "required_missing": len(required - value.keys()),
        "required_one_level_deeper": bool(required)
        and any(isinstance(child, dict) and required <= child.keys() for child in value.values()),
    }


def validated_analysis(text: str, schema: dict[str, Any]) -> dict[str, Any]:
    """Parse one complete JSON object and validate it without coercion."""
    if len(text.encode()) > MAX_RESULT_BYTES:
        raise ValueError(f"Analysis JSON exceeds {MAX_RESULT_BYTES} bytes.")

    def reject_constant(value: str) -> Any:
        raise ValueError(f"Non-finite JSON number: {value}")

    try:
        value = json.loads(text, parse_constant=reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Analysis must be one complete JSON object, without Markdown.") from exc
    if not isinstance(value, dict):
        raise ValueError("Analysis root must be a JSON object.")
    try:
        json.dumps(value, allow_nan=False)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Analysis must contain finite JSON values.") from exc
    value = cast(dict[str, Any], _without_absent(value, schema))
    errors = list(islice(Draft202012Validator(schema).iter_errors(value), 8))
    if errors:
        # Do not echo model values or source document content in errors.
        details = [
            f"{'/'.join(str(p) for p in error.absolute_path) or '$'}: failed {error.validator}"
            for error in errors[:8]
        ]
        raise ValueError("; ".join(details))
    return value
