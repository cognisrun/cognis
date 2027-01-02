"""Caller-specific conversation display metadata, never permission to use an agent."""

from __future__ import annotations

from datetime import UTC

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.api.models import ConversationResponse
from cognis.core.a2a_policy import A2A_CONTEXT_TYPE
from cognis.core.agent_registry import REMOTE_CONTACT_AGENT_ID
from cognis.core.federation.people import remote_authors
from cognis.core.image_variants import avatar_image_url
from cognis.core.project_access import (
    resolve_agent_use_grant,
    resolve_project_role,
    role_satisfies,
)
from cognis.core.project_identity import project_color
from cognis.store.conversation_reads import list_conversation_read_markers
from cognis.store.models import Agent, Conversation
from cognis.store.queries import get_project


async def enrich_conversation_identity(
    session: AsyncSession,
    items: list[ConversationResponse],
    *,
    user_email: str,
    can_mutate: bool,
) -> list[ConversationResponse]:
    """Enrich already-authorized rows; never expose full inaccessible agent configs."""
    agents = (
        {
            row.agent_id: row
            for row in (
                await session.scalars(
                    select(Agent).where(Agent.agent_id.in_({item.agent_id for item in items}))
                )
            ).all()
        }
        if items
        else {}
    )
    shared_reads = await list_conversation_read_markers(
        session,
        user_email,
        [item.conversation_id for item in items if item.is_readonly_for_caller],
    )
    # A response for a reader does not say who the other side of the conversation is.
    foreign = [item.conversation_id for item in items if item.context.type == A2A_CONTEXT_TYPE]
    authors = await remote_authors(
        session,
        await session.scalars(select(Conversation).where(Conversation.conversation_id.in_(foreign)))
        if foreign
        else (),
    )
    own_agents: list[str] | None = None
    for item in items:
        item.author = authors.get(item.conversation_id)
        if item.is_readonly_for_caller:
            read_at = shared_reads.get(item.conversation_id)
            item.last_read_at = read_at
            message_at = item.last_message_at
            if message_at is not None and message_at.tzinfo is None:
                message_at = message_at.replace(tzinfo=UTC)
            item.has_unread = message_at is not None and (read_at is None or message_at > read_at)
        if item.project_id:
            project = await get_project(session, item.project_id)
            if project and (await resolve_project_role(session, project, user_email)).role:
                item.project_name = project.name
                item.project_color = project_color(project.project_id, project.metadata_json)
                icon = (project.metadata_json or {}).get("icon")
                item.project_icon = icon if isinstance(icon, str) and len(icon) <= 64 else None
                item.project_avatar_url = (
                    avatar_image_url(project.avatar_image_id)
                    if project.avatar_image_id
                    else project.avatar_url
                )
        if item.remote_agent is not None:
            item.agent_display_name = item.remote_agent.name
            continue
        agent = agents.get(item.agent_id)
        if agent is None:
            continue
        remote = item.context.platform_data.get("remote_person")
        if agent.agent_id == REMOTE_CONTACT_AGENT_ID and isinstance(remote, dict):
            # Always with the instance, because the name is the other side's own choice.
            item.agent_display_name = f"{remote.get('name')} · {remote.get('instance')}"
            continue
        item.agent_display_name = agent.display_name or agent.name
        if agent.avatar_image_id:
            # The owner reads their agent's avatar directly; only shared readers
            # need the conversation grant. One URL per avatar keeps it cached once.
            item.agent_avatar_url = avatar_image_url(
                agent.avatar_image_id,
                conversation_id=None if agent.owner_email == user_email else item.conversation_id,
            )
        else:
            item.agent_avatar_url = agent.avatar_url
        if (
            item.is_readonly_for_caller
            and can_mutate
            and agent.status == "active"
            # What somebody elsewhere wrote stays a conversation with them.
            and item.context.type != A2A_CONTEXT_TYPE
        ):
            candidates: list[str] = []
            if agent.owner_email == user_email or await resolve_agent_use_grant(
                session,
                agent_id=agent.agent_id,
                user_email=user_email,
                project_id=item.project_id,
            ):
                candidates.append(agent.agent_id)
            # A member continues with any of their own agents: membership is what lets a
            # person work in the project, not the source agent being shared with them.
            if item.project_id:
                project = await get_project(session, item.project_id)
                role = (await resolve_project_role(session, project, user_email)).role
                if (
                    project is not None
                    and project.status == "active"
                    and role_satisfies(role, "use")
                ):
                    if own_agents is None:
                        own_agents = await _own_chat_agents(session, user_email)
                    candidates += [
                        agent_id for agent_id in own_agents if agent_id not in candidates
                    ]
            item.continue_agent_ids = candidates
            item.can_continue = bool(candidates)
    return items


async def _own_chat_agents(session: AsyncSession, user_email: str) -> list[str]:
    rows = await session.scalars(
        select(Agent.agent_id)
        .where(
            Agent.owner_email == user_email,
            Agent.status == "active",
            Agent.agent_type == "primary",
            Agent.is_system.is_(False),
            ~Agent.agent_id.startswith("system:"),
        )
        .order_by(Agent.name, Agent.agent_id)
    )
    return list(rows.all())
