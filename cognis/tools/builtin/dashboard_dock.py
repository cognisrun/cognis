"""dashboard_dock: an agent manages its person's dashboard dock: the kept items and the open items."""

from __future__ import annotations

from typing import Any

from cognis.api.models import MAX_DOCK_PINS
from cognis.core.dock_open_items import DockOpenItemsService
from cognis.core.user_preferences import UserPreferencesService
from cognis.models.tool import NativeToolDefinition as ToolDefinition
from cognis.models.tool import ToolCapability, ToolSource
from cognis.runtime_context import RuntimeAccessContext
from cognis.tools.registry import ToolExecutionContext

_ITEM = {
    "type": "string",
    "description": (
        "agent:<agent_id> for an agent, app:<app_id> for an app (its package configuration id), "
        "project:<project_id> for a project, conversation:<conversation_id> for a chat. For "
        "close_open, an item from list_open (conversation:, agent:, task:, schedule:, artifact:, "
        "deliverable: or shared: and its id)."
    ),
}

DASHBOARD_DOCK_TOOL = ToolDefinition(
    name="dashboard_dock",
    description=(
        "List or change the agents, apps, projects and chats the person keeps in their dashboard dock (Keep in "
        "Dock). Kept items always show, first and in this order; other agents, apps and projects show by recent "
        "activity, and a chat shows only while kept. list returns the kept items; pin adds one (at position, else last); unpin "
        "removes one; set replaces the whole ordered list. The dock also shows the items the person has open, "
        "the same on all their devices: list_open returns them, most recently used first; close_open closes one "
        "on every device. Open items belong to the main dashboard, or to a project's dashboard with project_id."
    ),
    parameters={
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "pin", "unpin", "set", "list_open", "close_open"],
            },
            "item": _ITEM,
            "position": {
                "type": "integer",
                "minimum": 0,
                "description": "Zero-based position for pin; omit to add at the end.",
            },
            "items": {"type": "array", "items": _ITEM, "maxItems": MAX_DOCK_PINS},
            "project_id": {
                "type": "string",
                "minLength": 1,
                "description": (
                    "For list_open and close_open: the project whose dashboard it is; omit for the "
                    "main dashboard."
                ),
            },
        },
        "required": ["action"],
    },
    source=ToolSource(type="builtin"),
    category="system",
    read_only=False,
    capabilities=[ToolCapability.WRITE],
)


def dashboard_dock_tools() -> list[ToolDefinition]:
    """Return the dashboard dock tool definition."""
    return [DASHBOARD_DOCK_TOOL]


def build_dashboard_dock_tool_handlers(
    service: UserPreferencesService,
    open_items: DockOpenItemsService,
    runtime_access: RuntimeAccessContext | None,
) -> dict[str, Any]:
    """Build the dashboard dock handler for the runtime's controller-verified user.

    The person is the one the controller built this runtime for, never a value
    from the call or the executor configuration.
    """

    async def handler(arguments: dict[str, Any], context: ToolExecutionContext) -> dict[str, Any]:
        del context
        user_email = runtime_access.user_email if runtime_access is not None else None
        if not user_email:
            raise ValueError("User context is unavailable")
        action = arguments.get("action")
        if action in ("list_open", "close_open"):
            project_id = arguments.get("project_id")
            if project_id is not None and (not isinstance(project_id, str) or not project_id):
                raise ValueError("project_id must be a project id")
            if action == "list_open":
                opened = await open_items.list(user_email, project_id)
            else:
                item = arguments.get("item")
                if not isinstance(item, str):
                    raise ValueError("close_open needs item: one of the items list_open returns")
                opened = await open_items.close(user_email, item, project_id)
            return {
                "project_id": project_id,
                "open": [entry.model_dump(mode="json") for entry in opened.items],
            }
        if action == "list":
            return {"pins": await service.dock_pins(user_email)}
        if action == "set":
            items = arguments.get("items")
            if not isinstance(items, list):
                raise ValueError("set needs items: the whole ordered list")
            preferences = await service.set_pins(user_email, [str(item) for item in items])
            return {"pins": preferences.display.dock_pins}
        item = arguments.get("item")
        if action not in ("pin", "unpin") or not isinstance(item, str):
            raise ValueError("pin and unpin need item")
        if action == "unpin":
            preferences = await service.unpin(user_email, item)
        else:
            position = arguments.get("position")
            preferences = await service.pin(
                user_email, item, position if isinstance(position, int) else None
            )
        return {"pins": preferences.display.dock_pins}

    return {DASHBOARD_DOCK_TOOL.name: handler}
