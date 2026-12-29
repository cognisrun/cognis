"""Manifest values: JSON literals, ``$eval``, ``$text``, ``$asset`` and ``$map``.

Expressions run in the workflow sandbox (:mod:`cognis.core.workflow_rendering`)
with the extra filters ``sha256_12`` and ``digest12`` and Jinja's ``map``,
``selectattr``, ``rejectattr``, ``unique`` and ``list``. Asset content is loaded
verbatim and never rendered. ``$map`` evaluates ``as`` once per element of a
list expression, with the element bound to ``item``.

A resource created by the same plan has no ID yet. Its context ID is a sentinel
of the real shape; strings built from it become typed placeholders
(``{"$new": key, "slice": [a, b] | None, "prefix": ..., "suffix": ...}``) that
apply substitutes with the created ID.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from typing import Any

from jinja2.filters import do_list, do_map, do_rejectattr, do_selectattr, do_unique

from cognis.core.workflow_rendering import WorkflowRenderer, WorkflowRenderError

COMPUTED_AT_APPLY = "<computed at apply>"
_SPECIAL = ("$eval", "$text", "$asset", "$map")
_WINDOW = 12


class ExpressionError(ValueError):
    """A manifest value could not be evaluated."""


def sha256_12(value: str) -> str:
    """First 12 hex characters of the SHA-256 of a string."""
    return hashlib.sha256(str(value).encode()).hexdigest()[:12]


def digest12(value: Any) -> str:
    """First 12 hex characters of the SHA-256 of sorted-key JSON (default separators)."""
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:12]


class ManifestRenderer(WorkflowRenderer):
    """The workflow sandbox with the manifest filters."""

    def __init__(self) -> None:
        super().__init__()
        self._environment.filters.update(
            {
                "sha256_12": sha256_12,
                "digest12": digest12,
                # Jinja's list filters, so a manifest can derive one list from
                # config lists (attribute access stays sandboxed).
                "map": do_map,
                "selectattr": do_selectattr,
                "rejectattr": do_rejectattr,
                "unique": do_unique,
                "list": do_list,
            }
        )


class Evaluator:
    """Evaluate manifest values against one context."""

    def __init__(
        self,
        read_asset: Callable[[str], str],
        localize: Callable[[str], str] | None = None,
    ) -> None:
        self._renderer = ManifestRenderer()
        self._read_asset = read_asset
        # Fills catalog placeholders in package text (literals, ``$text`` templates and
        # assets), never in evaluated values, which can carry the person's data.
        self._localize = localize or (lambda text: text)

    def evaluate(
        self, value: Any, context: Mapping[str, Any], path: str = "$", *, static_only: bool = False
    ) -> Any:
        """Return the native JSON value; with static_only, leave dynamic expressions unknown."""
        if isinstance(value, list):
            return [
                self.evaluate(item, context, f"{path}[{index}]", static_only=static_only)
                for index, item in enumerate(value)
            ]
        if isinstance(value, str):
            return self._localize(value)
        if not isinstance(value, dict):
            return value
        special = [key for key in _SPECIAL if key in value]
        if not special:
            return {
                key: self.evaluate(item, context, f"{path}.{key}", static_only=static_only)
                for key, item in value.items()
            }
        if static_only and any(key != "$asset" for key in special):
            return None
        try:
            if special == ["$eval"] and set(value) == {"$eval"}:
                return self._renderer.render_native("{{ " + value["$eval"] + " }}", dict(context))
            if special == ["$text"] and set(value) == {"$text"}:
                return self._renderer.render_text(self._localize(value["$text"]), dict(context))
            if special == ["$asset"] and set(value) <= {"$asset", "as"}:
                text = self._read_asset(value["$asset"])
                if value.get("as", "text") == "json":
                    return self._localized(json.loads(text))
                return self._localize(text)
            if special == ["$map"] and set(value) == {"$map", "as"}:
                items = self.evaluate({"$eval": value["$map"]}, context, path)
                if items is None:
                    return []
                if not isinstance(items, list):
                    raise ExpressionError(f"{path}: $map needs a list")
                return [
                    self.evaluate(value["as"], {**context, "item": item}, f"{path}[{index}]")
                    for index, item in enumerate(items)
                ]
        except WorkflowRenderError as exc:
            raise ExpressionError(f"{path}: {exc}") from exc
        raise ExpressionError(f"{path}: malformed {special[0]} value")

    def _localized(self, value: Any) -> Any:
        if isinstance(value, str):
            return self._localize(value)
        if isinstance(value, list):
            return [self._localized(item) for item in value]
        if isinstance(value, dict):
            return {key: self._localized(item) for key, item in value.items()}
        return value


def sentinel(prefix: str, seed: str, key: str) -> str:
    """A stand-in ID of the real shape for a resource the plan creates."""
    return prefix + hashlib.sha256(f"{seed}:{key}".encode()).hexdigest()[:32]


def to_placeholders(value: Any, sentinels: Mapping[str, str]) -> Any:
    """Replace every string built from a sentinel with its typed placeholder."""
    if isinstance(value, list):
        return [to_placeholders(item, sentinels) for item in value]
    if isinstance(value, dict):
        return {key: to_placeholders(item, sentinels) for key, item in value.items()}
    if isinstance(value, str):
        return _string_placeholder(value, sentinels)
    return value


def _string_placeholder(value: str, sentinels: Mapping[str, str]) -> Any:
    """The leftmost created ID in ``value`` as a placeholder; the rest stays in ``suffix``.

    A string naming several created IDs nests: ``suffix`` is then itself a placeholder.
    """
    found: tuple[int, int, int, int, str] | None = None
    for key, stand_in in sentinels.items():
        hit = _locate(value, stand_in)
        if hit is not None and (found is None or hit[0] < found[0]):
            found = (*hit, key)
    if found is None:
        return value
    start, end, a, b, key = found
    return {
        "$new": key,
        "slice": None if (a, b) == (0, len(sentinels[key])) else [a, b],
        "prefix": value[:start],
        "suffix": _string_placeholder(value[end:], sentinels),
    }


def _locate(text: str, stand_in: str) -> tuple[int, int, int, int] | None:
    """The leftmost piece of ``stand_in`` in ``text``: (start, end, a, b) with text[start:end] == stand_in[a:b]."""
    windows = {
        stand_in[offset : offset + _WINDOW]: offset for offset in range(len(stand_in) - _WINDOW + 1)
    }
    for start in range(len(text) - _WINDOW + 1):
        a = windows.get(text[start : start + _WINDOW])
        if a is None:
            continue
        end, b = start + _WINDOW, a + _WINDOW
        while b < len(stand_in) and end < len(text) and text[end] == stand_in[b]:
            b, end = b + 1, end + 1
        return start, end, a, b
    return None


def display_text(value: Any) -> str:
    """A placeholder as people read it: ``journal-collect-<new journal>``."""
    if isinstance(value, dict) and "$new" in value:
        return f"{value['prefix']}<new {value['$new']}>{display_text(value['suffix'])}"
    return str(value)


def has_placeholders(value: Any) -> bool:
    """Whether a value still holds a typed placeholder or a value computed at apply."""
    if isinstance(value, list):
        return any(has_placeholders(item) for item in value)
    if isinstance(value, dict):
        return "$new" in value or any(has_placeholders(item) for item in value.values())
    return isinstance(value, str) and value == COMPUTED_AT_APPLY


def holds_placeholder(value: Any) -> bool:
    """Whether a value has a mapping shaped like a typed placeholder (a ``$new`` key).

    Only the planner makes placeholders, from its own sentinels; package values and
    live data never may, or apply would resolve them to a resource the plan names.
    """
    if isinstance(value, list):
        return any(holds_placeholder(item) for item in value)
    if isinstance(value, dict):
        return "$new" in value or any(holds_placeholder(item) for item in value.values())
    return False


def new_reference(key: str) -> dict[str, Any]:
    """The placeholder of the whole ID of a resource the same plan creates."""
    return {"$new": key, "slice": None, "prefix": "", "suffix": ""}


_PLACEHOLDER_KEYS = frozenset({"$new", "slice", "prefix", "suffix"})


def substitute(value: Any, created: Mapping[str, str]) -> Any:
    """Replace typed placeholders with the IDs of the created resources."""
    if isinstance(value, list):
        return [substitute(item, created) for item in value]
    if isinstance(value, dict):
        if "$new" in value:
            span = value.get("slice")
            if (
                set(value) != _PLACEHOLDER_KEYS
                or not isinstance(value["prefix"], str)
                or not isinstance(value["suffix"], str | dict)
                or not (
                    span is None
                    or (
                        isinstance(span, list)
                        and len(span) == 2
                        and all(isinstance(bound, int) for bound in span)
                    )
                )
            ):
                raise ExpressionError("malformed placeholder")
            ident = created[value["$new"]]
            piece = (
                ident if value["slice"] is None else ident[value["slice"][0] : value["slice"][1]]
            )
            return f"{value['prefix']}{piece}{substitute(value['suffix'], created)}"
        return {key: substitute(item, created) for key, item in value.items()}
    return value
