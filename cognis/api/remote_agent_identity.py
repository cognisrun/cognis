"""The label of a conversation with an agent of another instance."""

from __future__ import annotations

from typing import Any

from cognis.api.models import RemoteAgentIdentity
from cognis.core.a2a_remote import is_remote_agent_conversation, remote_agent_of


def remote_agent_identity(row: Any) -> RemoteAgentIdentity | None:
    """Return which agent answers there, or None if it is one of this instance."""
    if not is_remote_agent_conversation(row):
        return None
    agent = remote_agent_of(row)
    return RemoteAgentIdentity(
        agent_id=agent.alias,
        item_id=agent.item_id,
        name=agent.name,
        owner_name=agent.owner_name,
        owner_handle=agent.owner_handle,
        instance=agent.instance,
        is_external=agent.is_external,
        project_id=agent.item_id if agent.project_name is not None else None,
        project_name=agent.project_name,
    )
