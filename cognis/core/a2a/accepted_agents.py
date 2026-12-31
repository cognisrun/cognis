"""Which agents elsewhere a person can use, and their chats with them (11.4, 11.5).

An accepted incoming item of kind ``agent`` is the whole authority: it belongs to one person,
and what that person and their own agents do with it goes through :meth:`AcceptedAgents.find`.
For an external agent it is the person's own row of :mod:`cognis.core.a2a.external_agents`.
:class:`RemoteTasks` asks for the same again before every request.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.a2a.external_agents import ExternalAgent, ExternalAgents
from cognis.core.a2a.reasons import Reason, RemoteTaskError
from cognis.core.a2a_remote import (
    REMOTE_AGENT_ID,
    REMOTE_CONTEXT_TYPE,
    RemoteAgentRef,
    aliased_external_agent,
    aliased_item,
    aliased_project_agent,
    remote_agent_context,
)
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.identity import origin_authority
from cognis.core.federation.incoming import (
    MAX_LISTED,
    IncomingItem,
    IncomingItems,
    ItemReference,
    ItemStatus,
)
from cognis.core.federation.shared_projects import SharedProjects
from cognis.core.feedback.primitives import FeedbackError
from cognis.core.session import _to_conversation_model
from cognis.models.session import ConversationContext, ConversationModel
from cognis.store.federation_models import ExternalAgentRow, FederationInboundItemRow
from cognis.store.models import Conversation

_ACCEPTED: Final[tuple[ItemStatus, ...]] = ("accepted",)


class AcceptedAgents:
    """The agents of other instances that people here accepted."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        incoming: IncomingItems,
        external: ExternalAgents,
        projects: SharedProjects,
        session_manager: Any,
    ) -> None:
        """``projects`` have agents too. ``session_manager`` owns the conversations."""
        self._session_factory = session_factory
        self._incoming = incoming
        self._external = external
        self._projects = projects
        self._session_manager = session_manager

    async def usable(self, email: str) -> Sequence[IncomingItem]:
        """List the agents that a person can use now, the most recently changed first."""
        page = await self._incoming.list_items(
            email, statuses=_ACCEPTED, kind="agent", limit=MAX_LISTED
        )
        return [item for item in page.items if item.agent_id is not None and item.available]

    async def usable_external(self, email: str) -> Sequence[ExternalAgent]:
        """List the external agents that a person can use now, by their names."""
        return [
            agent for agent in await self._external.list_agents(email) if agent.status == "ready"
        ]

    async def find(self, email: str, agent_id: str) -> RemoteAgentRef:
        """Return the agent that a person names by its alias.

        Raises :class:`RemoteTurnError` when they cannot use it, whatever the reason.
        """
        if (external_id := aliased_external_agent(agent_id)) is not None:
            access = await self._external.access(email, external_id)
            return RemoteAgentRef(
                item_id=external_id,
                agent_id=external_id,
                name=access.name,
                owner_name="",
                owner_handle="",
                instance=origin_authority(access.origin),
            )
        item_id = aliased_item(agent_id)
        item = await self._incoming.resolve(email, item_id) if item_id is not None else None
        if item is not None and item.kind == "project":
            return await self._of_project(email, item, agent_id.strip())
        if item is None or item.agent_id is None or aliased_project_agent(agent_id) is not None:
            raise RemoteTaskError(await self._why_not(email, item_id))
        view = await self._incoming.get(email, item.item_id)
        return RemoteAgentRef(
            item_id=item.item_id,
            agent_id=item.agent_id,
            name=view.title,
            owner_name=view.owner.display_name,
            owner_handle=view.owner.handle,
            instance=view.owner.instance,
        )

    async def projects(self, email: str) -> Sequence[str]:
        """Return the projects of other instances whose agents a person can use now."""
        return [
            project.project_id
            for project in await self._projects.every_project(email)
            if project.available and project.role == "member"
        ]

    async def _of_project(self, email: str, item: ItemReference, alias: str) -> RemoteAgentRef:
        """Ask the project's instance for one of its agents. Nothing about them is kept here."""
        try:
            project = await self._projects.detail(email, item.item_id)
        except FeedbackError as exc:
            ended = exc.status in {404, 409, 410}
            raise RemoteTaskError(Reason.ACCESS_ENDED if ended else Reason.UNAVAILABLE) from exc
        agent = next((agent for agent in project.agents if agent.agent_id == alias), None)
        if agent is None:
            raise RemoteTaskError(Reason.NOT_OFFERED)
        return RemoteAgentRef(
            item_id=item.item_id,
            agent_id=f"{item.remote_id}-{aliased_project_agent(alias)}",
            name=agent.name,
            owner_name=agent.owner.name,
            owner_handle=agent.owner.handle,
            instance=project.instance,
            project_name=project.name,
        )

    async def _why_not(self, email: str, item_id: str | None) -> Reason:
        try:
            item = await self._incoming.get(email, item_id or "")
        except FederationSharingError:
            return Reason.ACCESS_ENDED
        usable = item.kind == "agent" and item.status == "accepted" and not item.available
        return Reason.INACTIVE if usable else Reason.ACCESS_ENDED

    async def open_chat(self, email: str, agent_id: str) -> tuple[ConversationModel, bool]:
        """Return the latest chat with a remote agent, or a new one, and whether it is new."""
        agent = await self.find(email, agent_id)
        latest = select(Conversation).where(
            Conversation.user_email == email, Conversation.status == "active"
        )
        if agent.is_external:
            latest = latest.join(
                ExternalAgentRow,
                ExternalAgentRow.local_conversation_id == Conversation.conversation_id,
            ).where(ExternalAgentRow.external_agent_id == agent.item_id)
        elif agent.project_name is None:
            latest = latest.join(
                FederationInboundItemRow,
                FederationInboundItemRow.local_conversation_id == Conversation.conversation_id,
            ).where(FederationInboundItemRow.item_id == agent.item_id)
        else:
            # A project has many agents, so its item names no chat.
            latest = (
                latest.where(
                    Conversation.agent_id == REMOTE_AGENT_ID,
                    Conversation.context_type == REMOTE_CONTEXT_TYPE,
                    Conversation.context_data[REMOTE_CONTEXT_TYPE]["agent_id"].as_string()
                    == agent.agent_id,
                )
                .order_by(Conversation.last_message_at.desc(), Conversation.conversation_id)
                .limit(1)
            )
        async with self._session_factory() as session:
            row = await session.scalar(latest)
        if row is not None:
            return _to_conversation_model(row), False
        return await self.create_chat(email, agent_id), True

    async def create_chat(
        self, email: str, agent_id: str, *, title: str | None = None, visibility: str | None = None
    ) -> ConversationModel:
        """Start a chat of a person with a remote agent. Nothing is sent yet.

        One with an agent of a project is shared with the project, unless ``visibility`` says
        that it is private, as for a chat in a project here.
        """
        agent = await self.find(email, agent_id)
        conversation: ConversationModel = await self._session_manager.create_conversation(
            user_email=email,
            agent_id=REMOTE_AGENT_ID,
            context=ConversationContext(
                type=REMOTE_CONTEXT_TYPE, platform_data=remote_agent_context(agent)
            ),
            title=title,
            title_source="manual" if title else "unset",
            visibility="private" if agent.project_name is None else visibility or "project",
        )
        if agent.is_external:
            await self._external.note_chat(agent.item_id, conversation.conversation_id)
            return conversation
        if agent.project_name is not None:
            return conversation
        async with self._session_factory() as session:
            await session.execute(
                update(FederationInboundItemRow)
                .where(FederationInboundItemRow.item_id == agent.item_id)
                .values(local_conversation_id=conversation.conversation_id)
            )
            await session.commit()
        return conversation
