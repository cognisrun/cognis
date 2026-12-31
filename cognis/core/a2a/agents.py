"""Which agents people on other instances may use, and what the owner decided about that.

The grant of type ``agent`` is in the grant service (spec section 7.2). Beside it, an agent
has two settings that hold for everybody elsewhere: the hard step profile of their turns,
and whether results may contain documents. Every request and every turn reads all of it
again, so whatever ends access ends it for the next one.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.a2a.access_keys import AccessKeys, KeyCaller
from cognis.core.a2a_policy import AgentExposure, read_exposure, storable_profile
from cognis.core.federation.access import (
    FederatedAccess,
    ShareableType,
    SharedResource,
    SharedType,
    owners_who_blocked,
)
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.grants import FederationGrant
from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.projects import member_of, project_resource
from cognis.core.federation.sharing import FederationSharing
from cognis.core.runtime import ExecutorConfigurationError, require_explicit_executor
from cognis.core.step_profiles import StepProfileRegistry, StepProfileUnavailableError
from cognis.store.models import Agent, ProjectAgentRow
from cognis.store.project_queries import get_project_agent_use_assignment
from cognis.store.queries import lock_resource_share_transition

NO_AGENT = FederationSharingError(404, "not_found", "Agent not found")


async def _lock(session: AsyncSession, resource: SharedResource, owner_email: str) -> None:
    await lock_resource_share_transition(
        session, resource_type="agent", resource_id=resource.resource_id
    )


async def _title(session: AsyncSession, resource: SharedResource, owner_email: str) -> str | None:
    """Name an agent while it can work for others: its owner's, active, and a primary one."""
    agent = (
        await session.execute(
            select(Agent.display_name, Agent.name).where(
                Agent.agent_id == resource.resource_id,
                Agent.owner_email == owner_email,
                Agent.status == "active",
                Agent.agent_type == "primary",
                Agent.is_system.is_(False),
                Agent.hidden.is_(False),
            )
        )
    ).one_or_none()
    return None if agent is None else agent[0] or agent[1]


AGENT = ShareableType(capabilities=frozenset(), lock=_lock, title=_title)


def is_remote_grant(grant_id: str) -> bool:
    """Whether a grant ID of the sharing routes and tools names one of the grant service."""
    return grant_id.startswith("fgr_")


def agent_resource(agent_id: str) -> SharedResource:
    """Name an agent for the grant service."""
    return SharedResource(SharedType.AGENT, agent_id)


@dataclass(frozen=True, slots=True)
class Caller:
    """A remote person, as a verified request names them."""

    origin: InstanceOrigin
    username: str

    @property
    def person(self) -> str:
        """What the limits of one caller count."""
        return f"@{self.username} {self.origin}"

    @property
    def place(self) -> str:
        """What the limits of everybody at one place count."""
        return self.origin


class RemoteAgents:
    """The owner's side of opening an agent, and the check of everybody who then uses it."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        sharing: FederationSharing,
        step_profiles: StepProfileRegistry,
        keys: AccessKeys,
    ) -> None:
        """Makes agents shareable, so create it before requests are served."""
        self._session_factory = session_factory
        self._sharing = sharing
        self._step_profiles = step_profiles
        self._keys = keys
        sharing.access.register(SharedType.AGENT, AGENT)

    # --- For the owner ---

    async def share(
        self,
        owner_email: str,
        agent_id: str,
        person: str,
        *,
        executor_scope: str = "owner_executor",
        note: str | None = None,
    ) -> FederationGrant:
        """Let a remote person use an agent of the owner.

        ``person`` is a ``target_ref`` of a people search or a complete handle, which is
        looked up on its instance. Sharing again with somebody who has access changes
        nothing. Raises :class:`FederationSharingError`.
        """
        if executor_scope != "owner_executor":
            raise FederationSharingError(
                422,
                "validation_error",
                "For a person on another instance the agent runs on your executor.",
            )
        if note:
            raise FederationSharingError(
                422, "validation_error", "A share with a person on another instance has no note."
            )
        target_ref = await self._resolve(person)
        resource = agent_resource(agent_id)
        async with self._session_factory() as session:
            agent = await self._owned(session, owner_email, agent_id)
            try:
                require_explicit_executor(agent.execution)
            except ExecutorConfigurationError as exc:
                raise FederationSharingError(
                    400, "executor_configuration_invalid", str(exc)
                ) from exc
            if await _is_blocked(session, owner_email, target_ref):
                raise FederationSharingError(
                    409, "person_blocked", "You blocked this person or their instance."
                )
            grants = self._sharing.grants
            grant = await grants.active(session, resource, target_ref)
            if grant is None:
                grant = await grants.create(
                    session, owner_email=owner_email, resource=resource, target_ref=target_ref
                )
            grant_id = grant.grant_id
            await session.commit()
            listed = await grants.list_grants(session, owner_email=owner_email, resource=resource)
        return next(entry for entry in listed if entry.grant_id == grant_id)

    async def shares(self, owner_email: str, agent_id: str) -> list[FederationGrant]:
        """List who on other instances has the agent."""
        async with self._session_factory() as session:
            grants = await self._sharing.grants.list_grants(
                session, owner_email=owner_email, resource=agent_resource(agent_id)
            )
        return [grant for grant in grants if grant.status == "active"]

    async def revoke(self, owner_email: str, agent_id: str, grant_id: str) -> None:
        """End a remote person's access. Repeating it changes nothing."""
        async with self._session_factory() as session:
            grant = await self._sharing.grants.revoke(
                session, owner_email=owner_email, grant_id=grant_id
            )
            if (grant.resource_type, grant.resource_id) != (SharedType.AGENT.value, agent_id):
                raise FederationSharingError(404, "not_found", "This share does not exist.")
            await session.commit()

    async def exposure(self, owner_email: str, agent_id: str) -> AgentExposure:
        """Return what everybody elsewhere who has the agent gets."""
        async with self._session_factory() as session:
            await self._owned(session, owner_email, agent_id)
            exposure = await read_exposure(session, agent_id)
        assert exposure is not None
        return exposure

    async def set_exposure(
        self,
        owner_email: str,
        agent_id: str,
        *,
        step_profile_id: str | None = None,
        returns_documents: bool | None = None,
    ) -> AgentExposure:
        """Change what is given. The profile has to exist and be hard."""
        values: dict[str, str | bool | None] = {}
        if step_profile_id is not None:
            try:
                stored = await storable_profile(self._step_profiles, step_profile_id)
            except StepProfileUnavailableError as exc:
                raise FederationSharingError(400, "validation_error", exc.message) from exc
            values["federation_step_profile_id"] = stored
        if returns_documents is not None:
            values["federation_returns_documents"] = returns_documents
        async with self._session_factory() as session:
            await self._owned(session, owner_email, agent_id)
            if values:
                await session.execute(
                    update(Agent).where(Agent.agent_id == agent_id).values(**values)
                )
                await session.commit()
            exposure = await read_exposure(session, agent_id)
        assert exposure is not None
        return exposure

    async def _resolve(self, person: str) -> str:
        person = person.strip()
        if person.startswith("fpr_"):
            return person
        found = await self._sharing.people.search(person)
        if found.lookup == "unreachable":
            raise FederationSharingError(
                503,
                "instance_unreachable",
                "The person's instance does not answer. Try again later.",
            )
        if found.lookup != "found" or len(found.people) != 1:
            raise FederationSharingError(404, "person_not_found", "No such person was found.")
        return found.people[0].target_ref

    @staticmethod
    async def _owned(session: AsyncSession, owner_email: str, agent_id: str) -> Agent:
        agent = await session.get(Agent, agent_id)
        if agent is None or agent.owner_email != owner_email:
            raise NO_AGENT
        return agent

    # --- For the remote person ---

    async def authorize(
        self,
        session: AsyncSession,
        caller: Caller | KeyCaller,
        agent_id: str,
        *,
        lock: bool = False,
    ) -> FederatedAccess | None:
        """Decide whether a remote person may use the agent now. None means 404.

        The one check of every A2A request. An owner who blocked the person or their instance
        does not want their work either. Do not keep the result.

        ``agent_id`` is the ID of an agent that was shared alone, or ``<grant>-<agent>`` for
        one of a project that the person takes part in. The result always names the agent and
        its owner, and the project if there is one.
        """
        if isinstance(caller, KeyCaller):
            # A program has the one agent of its key and never a project (spec section 11.6).
            return await self._keys.authorize(session, caller, agent_id, lock=lock)
        grant_id, _, in_project = agent_id.partition("-")
        if is_remote_grant(grant_id) and in_project:
            project = await self._sharing.access.authorize(
                session, caller.origin, caller.username, grant_id, lock=lock
            )
            return await self._of_project(session, project, in_project, lock=lock)
        access = await self._sharing.access.authorize_resource(
            session, caller.origin, caller.username, agent_resource(agent_id), lock=lock
        )
        if access is None:
            return None
        if await _is_blocked(session, access.owner_email, access.principal_id):
            return None
        return access

    async def authorize_again(
        self,
        session: AsyncSession,
        caller: Caller | KeyCaller,
        agent_id: str,
        project_id: str | None,
        *,
        lock: bool = False,
    ) -> FederatedAccess | None:
        """Decide about work that was accepted before, by the agent and the project it is for."""
        if project_id is None:
            return await self.authorize(session, caller, agent_id, lock=lock)
        if isinstance(caller, KeyCaller):
            # No program has work in a project.
            return None
        project = await self._sharing.access.authorize_resource(
            session, caller.origin, caller.username, project_resource(project_id), lock=lock
        )
        return await self._of_project(session, project, agent_id, lock=lock)

    async def _of_project(
        self,
        session: AsyncSession,
        project: FederatedAccess | None,
        agent_id: str,
        *,
        lock: bool,
    ) -> FederatedAccess | None:
        """Return the access to an agent that a member uses in the project, by the local rule."""
        member = member_of(project) if project is not None else None
        if project is None or member is None:
            return None
        if lock:
            # Whoever takes the agent out of the project, or takes the consent back, waits.
            await session.execute(
                select(ProjectAgentRow.agent_id)
                .where(
                    ProjectAgentRow.project_id == member.project_id,
                    ProjectAgentRow.agent_id == agent_id,
                )
                .with_for_update()
            )
        assignment = await get_project_agent_use_assignment(
            session, agent_id=agent_id, user_email=member, project_id=member.project_id
        )
        agent = await session.get(Agent, agent_id) if assignment is not None else None
        if agent is None or await _is_blocked(session, agent.owner_email, project.principal_id):
            return None
        resource = agent_resource(agent_id)
        title = await self._sharing.access.title(session, resource, agent.owner_email)
        if title is None:
            return None
        return replace(
            project,
            owner_email=agent.owner_email,
            resource=resource,
            title=title,
            capabilities=frozenset(),
            project_id=member.project_id,
        )

    async def lock(self, session: AsyncSession, access: FederatedAccess) -> None:
        """Keep the project and the agent as they are until the transaction ends."""
        if access.project_id is not None:
            await lock_resource_share_transition(
                session, resource_type="project", resource_id=access.project_id
            )
        await lock_resource_share_transition(
            session, resource_type="agent", resource_id=access.resource.resource_id
        )


async def _is_blocked(session: AsyncSession, owner_email: str, principal_id: str) -> bool:
    return bool(await owners_who_blocked(session, principal_id, {owner_email}))
