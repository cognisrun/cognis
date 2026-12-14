"""Unified, authorization-scoped tool description and validation."""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from typing import Any

from jsonschema import Draft7Validator, SchemaError

from cognis import json_codec
from cognis.models.tool import (
    ToolDefinition,
    derive_native_input_schema,
    finalize_tool_descriptor,
    native_tool_classification_error,
    stable_tool_id,
    tool_display_name,
    tool_input_schema,
    tool_matches_identifier,
)
from cognis.tools.native_validation import (
    NativeValidationContext,
    registered_native_validator_ids,
    validate_native_operation_domains,
)

_REGISTRATION_AUDIT_LIMIT = 512
# Largest full multi-operation descriptor returned without an operation.
FULL_DESCRIPTOR_MAX_BYTES = 256_000
_registration_audits: OrderedDict[bytes, None] = OrderedDict()
_registration_audit_lock = threading.Lock()


def _registration_audit_key(tool: ToolDefinition) -> bytes | None:
    """Fingerprint all mutable contract fields, never just its declared hash."""
    try:
        payload = tool.model_dump_json(round_trip=True).encode("utf-8")
        # JSON-coercible Python values (tuple, integer mapping keys, bytes, ...)
        # must not alias valid JSON contracts in the reuse cache.
        if json_codec.decode(payload) != tool.model_dump(mode="python"):
            return None
        digest = hashlib.sha256(payload)
        digest.update(json_codec.encode(sorted(registered_native_validator_ids())))
    except (TypeError, ValueError, OverflowError):
        # Uncacheable definitions still receive the normal authoritative audit.
        return None
    return digest.digest()


def audit_tool_registration(tool: ToolDefinition) -> list[str]:
    """Reuse successful content-identical audits; never cache runtime authorization.

    Only fixed-size digests are retained. Explicit descriptor/domain audits and
    call validation remain uncached. In-place edits and validator-catalog changes
    invalidate reuse even when the declared descriptor hash was not refreshed.
    """
    if tool.source.type not in {"builtin", "controller", "executor"}:
        return []
    key = _registration_audit_key(tool)
    if key is not None:
        with _registration_audit_lock:
            if key in _registration_audits:
                _registration_audits.move_to_end(key)
                return []
    failures = audit_tool_descriptors([tool])
    if not failures and key is not None and _registration_audit_key(tool) == key:
        with _registration_audit_lock:
            _registration_audits[key] = None
            _registration_audits.move_to_end(key)
            while len(_registration_audits) > _REGISTRATION_AUDIT_LIMIT:
                _registration_audits.popitem(last=False)
    return failures


def resolve_available_tool(
    tools: list[ToolDefinition],
    identifier: str,
) -> ToolDefinition | None:
    """Resolve only within the caller's already authorization-filtered inventory."""

    matches = [
        tool
        for tool in tools
        if tool_matches_identifier(tool, identifier)
        or tool_display_name(tool) == identifier
        or tool.source.raw_tool_name == identifier
    ]
    if len(matches) != 1:
        return None
    return matches[0]


def describe_available_tool(
    tools: list[ToolDefinition],
    identifier: str,
    operation: str | None = None,
) -> dict[str, Any]:
    """Return the authoritative descriptor for one currently available tool."""

    tool = resolve_available_tool(tools, identifier)
    if tool is None:
        return {
            "valid": False,
            "error": "tool_not_available",
            "message": "No unique currently authorized tool matches the supplied identifier.",
        }
    assert tool.descriptor is not None
    if operation is not None:
        identity = {
            "tool_id": stable_tool_id(tool),
            "name": tool_display_name(tool),
            "callable_name": tool.name,
            "source": tool.source.model_dump(mode="json"),
            "category": tool.category,
            "read_only": tool.read_only,
        }
        selected = next(
            (
                candidate
                for candidate in tool.descriptor.operations
                if candidate.operation == operation
            ),
            None,
        )
        correction: dict[str, Any] = {}
        if selected is None and len(tool.descriptor.operations) == 1:
            selected = tool.descriptor.operations[0]
            correction = {
                "requested_operation": operation,
                "resolved_operation": selected.operation,
                "message": (
                    "This tool has only one operation; its authoritative schema is returned. "
                    "Omit operation when describing single-operation tools."
                ),
            }
        if selected is None:
            return {
                "valid": False,
                "error": "operation_not_available",
                "requested_operation": operation,
                "message": (
                    "The tool is available, but this operation name is not. "
                    "Use an exact name from available_operations or omit operation "
                    "to inspect the full descriptor."
                ),
                **identity,
                "available_operations": sorted(
                    candidate.operation for candidate in tool.descriptor.operations
                ),
            }
        descriptor = {
            "schema_version": tool.descriptor.schema_version,
            "schema_hash": tool.descriptor.schema_hash,
            "authority": tool.descriptor.authority,
            "operation": selected.model_dump(mode="json"),
        }
        if tool.descriptor.output_schema is not None:
            descriptor["output_schema"] = tool.descriptor.output_schema
        if tool.descriptor.annotations:
            descriptor["annotations"] = tool.descriptor.annotations
        return {
            "valid": True,
            **identity,
            "descriptor": descriptor,
            **correction,
        }
    full_descriptor = tool.descriptor.model_dump(mode="json")
    described = {
        "valid": True,
        "tool_id": stable_tool_id(tool),
        "name": tool_display_name(tool),
        "callable_name": tool.name,
        "description": tool.description,
        "source": tool.source.model_dump(mode="json"),
        "category": tool.category,
        "read_only": tool.read_only,
        "descriptor": full_descriptor,
    }
    if (
        len(tool.descriptor.operations) > 1
        and len(json_codec.encode(full_descriptor)) > FULL_DESCRIPTOR_MAX_BYTES
    ):
        # A tool result must stay recordable and readable; the operation
        # union of a large multi-operation tool is neither.
        slim: dict[str, Any] = {
            "schema_version": tool.descriptor.schema_version,
            "schema_hash": tool.descriptor.schema_hash,
            "authority": tool.descriptor.authority,
        }
        extensions = full_descriptor.get("extensions")
        if (
            extensions is not None
            and len(json_codec.encode(extensions)) <= FULL_DESCRIPTOR_MAX_BYTES // 4
        ):
            slim["extensions"] = extensions
        described["descriptor"] = slim
        described["operation_required"] = True
        described["message"] = (
            "This descriptor is too large to return whole. Call describe_tool again "
            "with one exact operation name from operations."
        )
        described.update(tool_operation_index(tool, limit=len(tool.descriptor.operations)))
    return described


def tool_operation_index(
    tool: ToolDefinition,
    *,
    limit: int = 25,
) -> dict[str, Any]:
    """Return compact operation discovery metadata without operation schemas."""

    assert tool.descriptor is not None
    operations = tool.descriptor.operations
    result: dict[str, Any] = {"operation_count": len(operations)}
    if len(operations) <= 1:
        return result
    capped = operations[:limit]
    result["operations"] = [
        {
            "operation": operation.operation,
            "summary": operation.summary,
            "mutation_kind": operation.mutation_kind.value,
        }
        for operation in capped
    ]
    if len(capped) < len(operations):
        result["operations_truncated"] = True
    return result


def validate_available_tool_call(
    tools: list[ToolDefinition],
    identifier: str,
    arguments: Any,
) -> dict[str, Any]:
    """Validate a proposed call against the same descriptor exposed to the model."""

    tool = resolve_available_tool(tools, identifier)
    if tool is None:
        return {
            "valid": False,
            "error": "tool_not_available",
            "message": "No unique currently authorized tool matches the supplied identifier.",
        }
    if not isinstance(arguments, dict):
        return {
            "valid": False,
            "tool_id": stable_tool_id(tool),
            "callable_name": tool.name,
            "errors": ["<root>: arguments must be a JSON object"],
        }
    errors = _schema_errors(tool_input_schema(tool), arguments)
    operation = selected_native_operation(tool, arguments)
    if operation is not None:
        errors.extend(_schema_errors(operation.input_schema, arguments))
    errors = list(dict.fromkeys(errors))
    return {
        "valid": not errors,
        "tool_id": stable_tool_id(tool),
        "callable_name": tool.name,
        "operation": operation.operation if operation is not None else tool.name,
        "schema_version": tool.descriptor.schema_version if tool.descriptor else None,
        "schema_hash": tool.descriptor.schema_hash if tool.descriptor else None,
        "errors": errors,
    }


async def validate_available_tool_call_with_context(
    tools: list[ToolDefinition],
    identifier: str,
    arguments: Any,
    context: NativeValidationContext | None,
) -> dict[str, Any]:
    """Validate schema and declared native domains without executing the tool."""

    result = validate_available_tool_call(tools, identifier, arguments)
    if not isinstance(arguments, dict):
        return result
    tool = resolve_available_tool(tools, identifier)
    operation = selected_native_operation(tool, arguments) if tool is not None else None
    if operation is None or tool is None or not tool.native_operations:
        return result
    if not result.get("valid") and "write_deliverable.rich" not in operation.validator_ids:
        return result
    issues = await validate_native_operation_domains(operation, arguments, context)
    if not issues:
        return result
    rejected = {
        **result,
        "valid": False,
        "errors": [
            {
                "code": issue.code,
                "path": issue.path,
                "message": issue.message,
            }
            for issue in issues
        ],
    }
    if not result.get("valid"):
        rejected["schema_errors"] = result.get("errors", [])
    return rejected


def resolve_descriptor_dynamic_options(
    tools: list[ToolDefinition],
    values_by_source: dict[str, list[Any]],
) -> list[ToolDefinition]:
    """Populate declared live options without changing tool authorization."""

    resolved: list[ToolDefinition] = []
    for tool in tools:
        if tool.descriptor is None:
            resolved.append(tool)
            continue
        changed = False
        operations = []
        for operation in tool.descriptor.operations:
            options = []
            for option in operation.dynamic_options:
                values = values_by_source.get(option.source)
                if values is None:
                    options.append(option)
                    continue
                changed = True
                options.append(option.model_copy(update={"values": list(values)}))
            operations.append(operation.model_copy(update={"dynamic_options": options}))
        if not changed:
            resolved.append(tool)
            continue
        descriptor = finalize_tool_descriptor(
            tool.descriptor.model_copy(update={"operations": operations})
        )
        if tool.native_operations:
            payload = tool.model_dump(mode="python")
            payload["descriptor"] = None
            payload["native_operations"] = operations
            resolved.append(ToolDefinition.model_validate(payload))
        else:
            resolved.append(tool.model_copy(update={"descriptor": descriptor}))
    return resolved


def audit_tool_descriptors(tools: list[ToolDefinition]) -> list[str]:
    """Return descriptor/schema/example consistency failures for native tools."""

    failures: list[str] = []
    for tool in tools:
        if tool.source.type not in {"builtin", "controller", "executor"}:
            continue
        classification_error = native_tool_classification_error(tool)
        if classification_error is not None:
            failures.append(f"{tool.name}: {classification_error}")
        if tool.descriptor is None:
            failures.append(f"{tool.name}: missing descriptor")
            continue
        if not tool.native_operations:
            failures.append(f"{tool.name}: native tool has no declared native_operations")
            continue
        if tool.parameters != tool.descriptor.input_schema:
            failures.append(f"{tool.name}: parameters diverge from descriptor input_schema")
        if tool.descriptor.operations != tool.native_operations:
            failures.append(f"{tool.name}: descriptor operations diverge from native declarations")
        try:
            derived = derive_native_input_schema(tool.native_operations)
        except ValueError as exc:
            failures.append(f"{tool.name}: invalid native operations: {exc}")
        else:
            if derived != tool.descriptor.input_schema:
                failures.append(f"{tool.name}: native operations do not derive descriptor schema")
        if not tool.descriptor.schema_hash.startswith("sha256:"):
            failures.append(f"{tool.name}: missing schema hash")
        if not tool.descriptor.operations:
            failures.append(f"{tool.name}: no operations")
        for operation in tool.descriptor.operations:
            unknown_validators = sorted(
                set(operation.validator_ids) - registered_native_validator_ids()
            )
            if unknown_validators:
                failures.append(
                    f"{tool.name}/{operation.operation}: unknown validators "
                    + ", ".join(unknown_validators)
                )
            if not operation.examples:
                failures.append(f"{tool.name}/{operation.operation}: no examples")
            for index, example in enumerate(operation.examples):
                errors = _schema_errors(operation.input_schema, example)
                if errors:
                    failures.append(
                        f"{tool.name}/{operation.operation} example {index}: {'; '.join(errors)}"
                    )
        try:
            round_trip = ToolDefinition.model_validate(tool.model_dump(mode="python"))
        except ValueError as exc:
            failures.append(f"{tool.name}: serialization round-trip failed: {exc}")
        else:
            if (
                round_trip.descriptor is None
                or round_trip.descriptor.schema_hash != tool.descriptor.schema_hash
            ):
                failures.append(f"{tool.name}: serialization round-trip changed schema hash")
    return failures


async def audit_native_tool_domains(
    tools: list[ToolDefinition],
    context: NativeValidationContext | None,
) -> list[str]:
    """Validate every declared native example through registered domain validators."""

    failures: list[str] = []
    for tool in tools:
        if not tool.native_operations:
            continue
        for operation in tool.native_operations:
            for index, example in enumerate(operation.examples):
                issues = await validate_native_operation_domains(
                    operation,
                    example,
                    context,
                )
                if issues:
                    failures.append(
                        f"{tool.name}/{operation.operation} example {index}: "
                        + "; ".join(
                            f"{issue.code}@{issue.path}: {issue.message}" for issue in issues
                        )
                    )
    return failures


def selected_native_operation(tool: ToolDefinition, arguments: dict[str, Any]) -> Any | None:
    """Select the canonical operation used by validation and runtime projections."""
    if tool.descriptor is None:
        return None
    selected = arguments.get("action")
    if isinstance(selected, str):
        for operation in tool.descriptor.operations:
            if operation.operation == selected:
                return operation
    if selected is None:
        for operation in tool.descriptor.operations:
            if "action" not in (operation.input_schema.get("properties") or {}):
                return operation
    if len(tool.descriptor.operations) == 1:
        return tool.descriptor.operations[0]
    return None


def _schema_errors(schema: dict[str, Any], arguments: dict[str, Any]) -> list[str]:
    try:
        validator = Draft7Validator(schema)
    except SchemaError as exc:
        return [f"<schema>: {exc.message}"]
    errors = sorted(validator.iter_errors(arguments), key=lambda error: list(error.absolute_path))
    return [
        f"{'.'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}"
        for error in errors[:10]
    ]
