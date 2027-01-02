"""What a person calls the things a setup owns.

A plan and the setup it creates both name their resources here, so the same
object reads the same in the review and in the setup's detail.
"""

from __future__ import annotations

from typing import Any

from cognis.store.deliverable_storage import (
    DeliverablePayloadIntegrityError,
    hydrate_deliverable_payload,
)


def agent_label(agent_id: str, agent: Any) -> str | None:
    """The agent's display name, or None when it has none beyond its ID."""
    name = (agent.display_name or agent.name) if agent is not None else None
    return name if name and name != agent_id else None


def grant_title(agent_name: str | None) -> str:
    """The title of the grant that gives an agent access to the app's data."""
    return f"Access for {agent_name}" if agent_name else "Agent access"


def hook_title(manifest: Any, hook_id: str, agent_name: str) -> str:
    """A hook assignment's title: the hook's name as agent settings show it, and the agent."""
    from cognis.core.hooks import BUNDLED_HOOKS, app_hook_id

    name = hook_id
    if hook_id in BUNDLED_HOOKS:
        name = BUNDLED_HOOKS[hook_id].name
    elif manifest is not None:
        for hook in manifest.hooks:
            if app_hook_id(manifest.id, hook.name) == hook_id:
                name = hook.definition.name
    return f"{name} for {agent_name}"


def schedule_title(name: str, agent_id: str | None, agent_name: str | None) -> str:
    """A schedule's title: its saved name without the agent ID it carries, then the agent.

    Journal's saved handler name ends in " - <agent ID>"; the agent's name replaces it.
    """
    short = name.removesuffix(f" - {agent_id}") if agent_id else name
    return f"{short} for {agent_name}" if agent_name and short != name else short


async def document_title(head: Any, artifact_store: Any) -> str | None:
    """The title of a document's live head: its Rich title, else its stored title.

    None when the head's stored file is gone or does not match its record: a setup
    whose document was lost must still be readable and plannable to repair it.
    """
    try:
        await hydrate_deliverable_payload(head, artifact_store)
    except (FileNotFoundError, DeliverablePayloadIntegrityError):
        return None
    return (head.rich_payload or {}).get("title") or head.title or None
