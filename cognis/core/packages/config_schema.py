"""Package config schemas: a JSON Schema subset with the ``x-cognis`` extensions.

The subset (draft 2020-12): ``type`` (one name or a list), ``properties``,
``required``, ``additionalProperties`` (boolean), ``items``, ``enum``,
``default``, ``minItems``, ``maxLength``, ``pattern``, ``title``,
``description``. Extensions: ``x-cognis`` (widget of a string),
``x-cognis-filter``, ``x-cognis-agent``, ``x-cognis-create-only`` and
``x-cognis-profile-of`` (the agent field next to an ``agent_profile`` one).
Anything else is a manifest error, so a package cannot rely on validation the
server does not perform.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from typing import Any

_KEYWORDS = frozenset(
    {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "enum",
        "default",
        "minItems",
        "maxLength",
        "pattern",
        "title",
        "description",
        "x-cognis",
        "x-cognis-filter",
        "x-cognis-agent",
        "x-cognis-create-only",
        "x-cognis-profile-of",
        "x-cognis-readers",
        # The capability of an ``integration`` field, which only the platform adds
        # (``requirements.with_field``).
        "x-cognis-capability",
    }
)
_TYPES = frozenset({"object", "array", "string", "integer", "number", "boolean", "null"})
WIDGETS = frozenset(
    {
        "agent",
        "agent_profile",
        "executor",
        "artifact",
        "timezone",
        "project",
        "credential",
        "cron",
        "integration",
    }
)


class ConfigSchemaError(ValueError):
    """The manifest's config schema uses something this subset does not support."""


class ConfigErrors(ValueError):
    """Config values that do not satisfy the schema; ``errors`` carry JSON pointer paths."""

    def __init__(self, errors: list[dict[str, str]]) -> None:
        super().__init__("; ".join(f"{item['path'] or '/'}: {item['message']}" for item in errors))
        self.errors = errors


@dataclass(frozen=True)
class WidgetValue:
    """A string value whose ``x-cognis`` widget names a Cognis object to verify."""

    path: str
    widget: str
    value: str
    # For ``agent_profile``: the agent its ``x-cognis-profile-of`` field names.
    agent: str | None = None


def check_schema(schema: Any, path: str = "") -> None:
    """Raise :class:`ConfigSchemaError` unless ``schema`` stays inside the subset."""
    if not isinstance(schema, dict):
        raise ConfigSchemaError(f"{path or '/'}: a schema must be an object")
    unknown = sorted(set(schema) - _KEYWORDS)
    if unknown:
        raise ConfigSchemaError(f"{path or '/'}: unsupported keyword {unknown[0]}")
    types = _types(schema)
    if not types or not types <= _TYPES:
        raise ConfigSchemaError(f"{path or '/'}: type must name {sorted(_TYPES)}")
    widget = schema.get("x-cognis")
    if widget is not None and (widget not in WIDGETS or "string" not in types):
        raise ConfigSchemaError(f"{path or '/'}: x-cognis {widget!r} needs a string widget")
    if "pattern" in schema:
        re.compile(schema["pattern"])
    properties = schema.get("properties") or {}
    for name, child in properties.items():
        check_schema(child, f"{path}/{name}")
        profile_of = child.get("x-cognis-profile-of")
        if (child.get("x-cognis") == "agent_profile") != (profile_of is not None):
            raise ConfigSchemaError(
                f"{path}/{name}: x-cognis 'agent_profile' and x-cognis-profile-of need each other"
            )
        if profile_of is not None and (
            not isinstance(profile_of, str)
            or not isinstance(properties.get(profile_of), dict)
            or properties[profile_of].get("x-cognis") != "agent"
        ):
            raise ConfigSchemaError(
                f"{path}/{name}: x-cognis-profile-of must name an agent field next to it"
            )
    if "items" in schema:
        check_schema(schema["items"], f"{path}/items")
        if schema["items"].get("x-cognis") == "agent_profile":
            raise ConfigSchemaError(f"{path}/items: a profile needs an agent field next to it")


def _types(schema: dict[str, Any]) -> set[str]:
    raw = schema.get("type")
    return set(raw) if isinstance(raw, list) else {raw} if isinstance(raw, str) else set()


def _type_of(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def validate_config(schema: dict[str, Any], value: Any) -> tuple[dict[str, Any], list[WidgetValue]]:
    """Return the config with schema defaults applied and the widget values to verify.

    Raises :class:`ConfigErrors` listing every violation with its path.
    """
    errors: list[dict[str, str]] = []
    widgets: list[WidgetValue] = []
    result = _validate(schema, copy.deepcopy(value), "", errors, widgets)
    if errors:
        raise ConfigErrors(errors)
    if not isinstance(result, dict):
        raise ConfigErrors([{"path": "", "message": "config must be an object"}])
    return result, widgets + chosen_profiles(schema, result)


def _validate(
    schema: dict[str, Any],
    value: Any,
    path: str,
    errors: list[dict[str, str]],
    widgets: list[WidgetValue],
) -> Any:
    types = _types(schema)
    kind = _type_of(value)
    if kind not in types and not (kind == "integer" and "number" in types):
        errors.append({"path": path, "message": f"expected {' or '.join(sorted(types))}"})
        return value
    if "enum" in schema and value not in schema["enum"]:
        errors.append({"path": path, "message": f"must be one of {schema['enum']}"})
    if kind == "object":
        properties = schema.get("properties") or {}
        for name in schema.get("required") or []:
            if name not in value:
                errors.append({"path": f"{path}/{name}", "message": "is required"})
        if schema.get("additionalProperties") is False:
            for name in sorted(set(value) - set(properties)):
                errors.append({"path": f"{path}/{name}", "message": "is not allowed"})
        for name, child in properties.items():
            if name in value:
                value[name] = _validate(child, value[name], f"{path}/{name}", errors, widgets)
            elif "default" in child:
                value[name] = copy.deepcopy(child["default"])
    elif kind == "array":
        if len(value) < int(schema.get("minItems", 0)):
            errors.append({"path": path, "message": f"needs at least {schema['minItems']} items"})
        if "items" in schema:
            value = [
                _validate(schema["items"], item, f"{path}/{index}", errors, widgets)
                for index, item in enumerate(value)
            ]
    elif kind == "string":
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            errors.append({"path": path, "message": f"is longer than {schema['maxLength']}"})
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append({"path": path, "message": "does not match the required pattern"})
        if schema.get("x-cognis") not in {None, "agent_profile"}:
            widgets.append(WidgetValue(path, schema["x-cognis"], value))
    return value


def widget_values(schema: dict[str, Any], value: Any, widget: str) -> list[str]:
    """The strings in a config whose schema field has the ``x-cognis`` ``widget``,
    such as the documents the person picked (``artifact``)."""
    if isinstance(value, str):
        return [value] if schema.get("x-cognis") == widget else []
    if isinstance(value, dict):
        properties = schema.get("properties") or {}
        return [
            found
            for name, child in properties.items()
            if name in value
            for found in widget_values(child, value[name], widget)
        ]
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        return [found for item in value for found in widget_values(schema["items"], item, widget)]
    return []


def chosen_profiles(schema: dict[str, Any], value: Any, path: str = "") -> list[WidgetValue]:
    """The agent profiles a config names, each with its agent; an empty one is not chosen."""
    found: list[WidgetValue] = []
    if isinstance(value, dict):
        for name, child in (schema.get("properties") or {}).items():
            item = value.get(name)
            if child.get("x-cognis") != "agent_profile":
                found += chosen_profiles(child, item, f"{path}/{name}")
            elif isinstance(item, str) and item:
                agent = value.get(child["x-cognis-profile-of"])
                found.append(
                    WidgetValue(
                        f"{path}/{name}",
                        "agent_profile",
                        item,
                        agent if isinstance(agent, str) and agent else None,
                    )
                )
    elif isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            found += chosen_profiles(schema["items"], item, f"{path}/{index}")
    return found


def create_only_paths(schema: dict[str, Any], path: str = "") -> list[str]:
    """JSON pointer paths of the fields marked ``x-cognis-create-only``."""
    found = [path] if schema.get("x-cognis-create-only") else []
    for name, child in (schema.get("properties") or {}).items():
        found += create_only_paths(child, f"{path}/{name}")
    return found


def pointer_get(value: Any, path: str) -> Any:
    """Read a JSON pointer, or ``None`` when any part is missing."""
    for part in [item for item in path.split("/") if item]:
        if isinstance(value, dict):
            value = value.get(part)
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return None
    return value
