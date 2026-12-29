"""app_keymap: an agent reads or changes the keys its person's apps answer to."""

from __future__ import annotations

from typing import Any

from cognis.core.user_preferences import UserPreferencesService
from cognis.models.tool import NativeToolDefinition as ToolDefinition
from cognis.models.tool import ToolCapability, ToolSource
from cognis.runtime_context import RuntimeAccessContext
from cognis.tools.registry import ToolExecutionContext

APP_KEYMAP_TOOL = ToolDefinition(
    name="app_keymap",
    description=(
        "Read or change the keyboard shortcut profile of the person's apps (Rich documents and their item "
        "lists), the same on all their devices. standard: j/k move, x select, e done, s snooze, t today, "
        "w this week, a ask, d start work, r reply, Enter detail, n new, z undo, ? shortcuts. vim adds h/l "
        "(close/open the detail, collapse/expand a group), gg/G (first/last), / (search), V (select a "
        "range) and u (undo). get returns the profile; set changes it."
    ),
    parameters={
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["get", "set"]},
            "keymap": {"type": "string", "enum": ["standard", "vim"], "description": "For set."},
        },
        "required": ["action"],
    },
    source=ToolSource(type="builtin"),
    category="system",
    read_only=False,
    capabilities=[ToolCapability.WRITE],
)


def app_keymap_tools() -> list[ToolDefinition]:
    """Return the app keymap tool definition."""
    return [APP_KEYMAP_TOOL]


def build_app_keymap_tool_handlers(
    service: UserPreferencesService, runtime_access: RuntimeAccessContext | None
) -> dict[str, Any]:
    """Build the app keymap handler for the runtime's controller-verified user."""

    async def handler(arguments: dict[str, Any], context: ToolExecutionContext) -> dict[str, Any]:
        del context
        user_email = runtime_access.user_email if runtime_access is not None else None
        if not user_email:
            raise ValueError("User context is unavailable")
        action = arguments.get("action")
        if action == "get":
            return {"keymap": await service.keymap(user_email)}
        keymap = arguments.get("keymap")
        if action != "set" or keymap not in ("standard", "vim"):
            raise ValueError("set needs keymap: standard or vim")
        preferences = await service.set_keymap(user_email, keymap)
        return {"keymap": preferences.display.keymap}

    return {APP_KEYMAP_TOOL.name: handler}
