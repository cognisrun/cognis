"""Size-bounded presentation of large JSON schemas.

An outline shows the outer levels of a document and replaces what does not fit
with ``{"$ref": "#/json/pointer"}``. Every pointer resolves in the original
document, so a reader can open any part later. This only affects presentation;
validation always uses the complete schema.
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Sequence
from typing import Any

_SCHEMA_MAPS = ("properties", "patternProperties", "definitions", "$defs", "dependentSchemas")
_SCHEMA_LISTS = ("allOf", "anyOf", "oneOf", "prefixItems")
_SCHEMA_VALUES = (
    "items",
    "additionalProperties",
    "contains",
    "propertyNames",
    "not",
    "then",
    "else",
)
_DEFINITION_MAPS = ("definitions", "$defs")
_CONDITIONAL_KEYS = {"if", "then", "else"}
# A reference costs about as much as a node of this size.
_INLINE_MAX_CHARS = 200
_HINT_MAX_CHARS = 90

# Container, key in it, original node, and the node's pointer.
_Child = tuple[Any, Any, Any, str]


def json_size(value: Any) -> int:
    """Return the length of *value* as compact JSON text."""

    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def resolve_pointer(document: Any, ref: str) -> Any:
    """Return the node a local ``#/...`` reference names; raise ``KeyError`` if absent."""

    if ref == "#":
        return document
    if not ref.startswith("#/"):
        raise KeyError(ref)
    node = document
    for token in ref[2:].split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and key in node:
            node = node[key]
        elif isinstance(node, list) and key.isascii() and key.isdigit() and int(key) < len(node):
            node = node[int(key)]
        else:
            raise KeyError(ref)
    return node


def outline(document: Any, refs: Sequence[str], *, max_chars: int) -> dict[str, Any]:
    """Render the referenced nodes of *document* within about *max_chars* characters.

    Nodes open level by level, so the budget goes to structure before detail. A
    node repeated elsewhere is shown once and referenced from the other places,
    preferring its named definition. The first requested node is always opened;
    further ones that do not fit are returned as a reference to themselves.
    """

    shown_at: dict[str, str] = {}
    for name in _DEFINITION_MAPS:
        definitions = document.get(name) if isinstance(document, dict) else None
        if isinstance(definitions, dict):
            for key, value in definitions.items():
                shown_at.setdefault(_content_key(value), _join(f"#/{name}", key))

    result: dict[str, Any] = {}
    queue: deque[_Child] = deque()
    for ref in dict.fromkeys(refs):
        node = resolve_pointer(document, ref)
        result[ref] = _reference(node, ref)
        shown_at[_content_key(node)] = ref
        queue.append((result, ref, node, ref))
    used = json_size(result)
    opened_any = False
    while queue:
        container, key, node, pointer = queue.popleft()
        canonical = shown_at.setdefault(_content_key(node), pointer)
        if canonical != pointer:
            reference = _reference(node, canonical)
            used += json_size(reference) - json_size(container[key])
            container[key] = reference
            continue
        shallow, children = _open(node, pointer)
        growth = json_size(shallow) - json_size(container[key])
        if opened_any and used + growth > max_chars:
            continue
        opened_any = True
        container[key] = shallow
        used += growth
        queue.extend(children)
    return result


def _content_key(node: Any) -> str:
    return json.dumps(node, sort_keys=True)


def _join(pointer: str, key: object) -> str:
    return f"{pointer}/{str(key).replace('~', '~0').replace('/', '~1')}"


def _reference(node: Any, pointer: str) -> dict[str, Any]:
    reference: dict[str, Any] = {"$ref": pointer}
    description = node.get("description") if isinstance(node, dict) else None
    if isinstance(description, str) and description:
        text = " ".join(description.split())
        if len(text) > _HINT_MAX_CHARS:
            text = text[: _HINT_MAX_CHARS - 1].rstrip() + "…"
        reference["description"] = text
    return reference


def _open(node: Any, pointer: str) -> tuple[Any, list[_Child]]:
    """Return a copy of *node* with its large children as references, and those children."""

    children: list[_Child] = []
    if not isinstance(node, (dict, list)):
        return node, children
    shallow: Any = node.copy()
    if isinstance(node, list) or f"{pointer}/".startswith("#/extensions/"):
        # Plain data, not a schema: every entry can be opened on its own.
        for key, child in enumerate(node) if isinstance(node, list) else node.items():
            _fold(shallow, key, child, _join(pointer, key), children)
        return shallow, children
    for name in _SCHEMA_VALUES:
        if name in node:
            _fold(shallow, name, node[name], _join(pointer, name), children)
    for name in _SCHEMA_LISTS:
        if isinstance(node.get(name), list):
            shallow[name] = list(node[name])
            for index, child in enumerate(node[name]):
                _fold(shallow[name], index, child, _join(_join(pointer, name), index), children)
    for name in _SCHEMA_MAPS:
        if isinstance(node.get(name), dict):
            shallow[name] = dict(node[name])
            for key, child in node[name].items():
                _fold(shallow[name], key, child, _join(_join(pointer, name), key), children)
    return shallow, children


def _fold(container: Any, key: Any, child: Any, pointer: str, children: list[_Child]) -> None:
    if not isinstance(child, (dict, list)) or json_size(child) <= _INLINE_MAX_CHARS:
        return
    if isinstance(child, dict) and "if" in child and child.keys() <= _CONDITIONAL_KEYS:
        # Keep the condition visible: it says which variant each branch describes.
        container[key], branches = _open(child, pointer)
        children.extend(branches)
        return
    container[key] = _reference(child, pointer)
    children.append((container, key, child, pointer))
