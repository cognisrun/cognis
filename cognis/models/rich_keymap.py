"""Keyboard shortcuts a Rich document declares (`payload.shortcuts`).

The viewer's keymap (`ui/src/lib/rich/keymap.ts`) answers to the reader's profile (standard or
Vim) plus these shortcuts. A shortcut binds one key to a declared action, an item slot, a page or
a param value. The built-in and reserved keys below mirror that module.
"""

from __future__ import annotations

import re
from typing import Annotated, Any

from pydantic import Field, TypeAdapter, model_validator

from cognis.models.rich_data import NAME_PATTERN, Definition

MAX_SHORTCUTS = 16

# Keys of the standard and Vim profiles: a document takes one only with `override: true`.
BUILT_IN_KEYS = frozenset("jkJKxestwadrnzmhlgGVu/")
# Keys a document can never take: they belong to the browser, the OS, the viewer or the sheet.
RESERVED_KEYS = frozenset({"?", " ", "Escape", "Enter", "Tab", "Backspace", "Delete"})
# The Cognis app's own shortcuts, written with `Mod` for Cmd (Apple) or Ctrl (elsewhere): Spotlight,
# the quick composer, find in the window and the window switcher. No document takes them, not even with
# `override: true`.
GLOBAL_APP_KEYS = {
    "mod+k": "Spotlight (⌘K)",
    "mod+shift+k": "the quick composer (⌘⇧K)",
    "mod+f": "find (⌘F)",
    "ctrl+tab": "the window switcher (Ctrl+Tab)",
    "ctrl+shift+tab": "the window switcher (Ctrl+Shift+Tab)",
    "ctrl+`": "the window switcher (Ctrl+`)",
    "ctrl+shift+`": "the window switcher (Ctrl+Shift+`)",
}
_MODIFIERS = {
    "cmd": "mod",
    "command": "mod",
    "meta": "mod",
    "⌘": "mod",
    "mod": "mod",
    "ctrl": "ctrl",
    "control": "ctrl",
    "⌃": "ctrl",
    "shift": "shift",
    "⇧": "shift",
    "alt": "alt",
    "option": "alt",
    "⌥": "alt",
}


def _global_app_key(key: str) -> str | None:
    """The Cognis shortcut a key spells (`Cmd+K`, `ctrl+k`, `⌘K`), if any."""
    text = key.strip().lower()
    for symbol in "⌘⌃⇧⌥":
        text = text.replace(symbol, f"{symbol}+")
    parts = [part.strip() for part in text.split("+") if part.strip()]
    if len(parts) < 2 or any(part not in _MODIFIERS for part in parts[:-1]):
        return None
    modifiers = {_MODIFIERS[part] for part in parts[:-1]}
    final = parts[-1]
    candidates = {"+".join([*sorted(modifiers), final])}
    # Ctrl is Mod outside Apple platforms, so Ctrl+K is Spotlight there.
    if "ctrl" in modifiers:
        candidates.add("+".join([*sorted((modifiers - {"ctrl"}) | {"mod"}), final]))
    return next((GLOBAL_APP_KEYS[name] for name in candidates if name in GLOBAL_APP_KEYS), None)


_SINGLE_KEY = r"^[A-Za-z0-9.,;'\[\]\-=/\\`?!@#$%^&*()+_<>:\"{}|~]$"


class RichShortcut(Definition):
    """One key and the thing it does: exactly one of `run`, `slot`, `page` or `param` (+ `value`)."""

    key: str = Field(min_length=1, max_length=32)
    label: str = Field(min_length=1, max_length=48)
    run: str | None = Field(default=None, pattern=NAME_PATTERN)
    slot: str | None = None
    page: str | None = Field(default=None, min_length=1, max_length=128)
    param: str | None = Field(default=None, pattern=NAME_PATTERN)
    value: str | int | float | bool | None = None
    override: bool = False

    @model_validator(mode="after")
    def _one_target(self) -> RichShortcut:
        taken = _global_app_key(self.key)
        if taken is not None:
            raise ValueError(
                f"shortcut key {self.key!r} is reserved for {taken} across Cognis; "
                "override does not apply"
            )
        if self.key in RESERVED_KEYS or re.fullmatch(_SINGLE_KEY, self.key) is None:
            raise ValueError(
                f"shortcut key {self.key!r} is reserved or not a single printable key; "
                "modifier combinations (Ctrl, Cmd, Alt), function keys, Enter, Esc, Tab, Space "
                "and ? belong to the browser, the OS and the viewer"
            )
        if self.key in BUILT_IN_KEYS and not self.override:
            raise ValueError(
                f"shortcut key {self.key!r} is a standard or Vim key; set override: true "
                "to replace it in this document"
            )
        targets = [name for name in ("run", "slot", "page", "param") if getattr(self, name)]
        if len(targets) != 1:
            raise ValueError("a shortcut needs exactly one of run, slot, page or param")
        if (self.param is None) != (self.value is None):
            raise ValueError("param and value go together")
        return self


SHORTCUTS_ADAPTER: TypeAdapter[list[RichShortcut]] = TypeAdapter(
    Annotated[list[RichShortcut], Field(max_length=MAX_SHORTCUTS)]
)


def _declared_slots(payload: dict[str, Any]) -> set[str]:
    from cognis.models.rich_items import ITEM_SLOTS
    from cognis.rendering.rich_pages import rich_block_roots

    slots: set[str] = set()

    def visit(blocks: list[Any]) -> None:
        for block in blocks:
            if not isinstance(block, dict):
                continue
            item = block.get("item")
            if block.get("type") == "data_table" and isinstance(item, dict):
                slots.update(name for name in ITEM_SLOTS if isinstance(item.get(name), dict))
            for key in ("blocks", "children", "items"):
                if isinstance(block.get(key), list):
                    visit(block[key])

    for blocks, _path in rich_block_roots(payload):
        visit(blocks)
    return slots


def validate_shortcuts_contract(payload: dict[str, Any]) -> None:
    """Reject unknown targets, duplicate keys and reserved or unannounced built-in keys."""
    from cognis.models.deliverable import RichPayloadValidationError

    if "shortcuts" not in payload:
        return
    try:
        shortcuts = SHORTCUTS_ADAPTER.validate_python(payload["shortcuts"])
        keys = [shortcut.key for shortcut in shortcuts]
        duplicates = sorted({key for key in keys if keys.count(key) > 1})
        if duplicates:
            raise ValueError(f"shortcut keys must be unique: {', '.join(duplicates)}")
        actions = payload.get("actions") or {}
        params = payload.get("params") or {}
        pages = {page.get("id") for page in payload.get("pages") or [] if isinstance(page, dict)}
        slots = _declared_slots(payload)
        for shortcut in shortcuts:
            if shortcut.run is not None and shortcut.run not in actions:
                raise ValueError(f"shortcut {shortcut.key!r} run must name a declared action")
            if shortcut.slot is not None and shortcut.slot not in slots:
                raise ValueError(f"shortcut {shortcut.key!r} slot must be declared by an item list")
            if shortcut.page is not None and shortcut.page not in pages:
                raise ValueError(f"shortcut {shortcut.key!r} page must name a declared page")
            if shortcut.param is not None:
                definition = params.get(shortcut.param)
                if not isinstance(definition, dict):
                    raise ValueError(f"shortcut {shortcut.key!r} param must be declared")
                options = definition.get("options")
                if isinstance(options, list) and shortcut.value not in [
                    option.get("value") if isinstance(option, dict) else option
                    for option in options
                ]:
                    raise ValueError(
                        f"shortcut {shortcut.key!r} value must be one of the param's options"
                    )
    except ValueError as exc:
        raise RichPayloadValidationError(
            reason="invalid_rich_shortcuts", path="$.shortcuts", expected=str(exc)
        ) from exc
    payload["shortcuts"] = [
        shortcut.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
        | {"key": shortcut.key, "label": shortcut.label}
        for shortcut in shortcuts
    ]
