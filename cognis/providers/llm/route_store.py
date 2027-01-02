"""Named route persistence and role inheritance, shared by agents and proxy."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import delete, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.llm.model_plans import GRADE_ROLES, GRADES
from cognis.providers.llm.recovery_policy import NamedRouteConfig
from cognis.providers.llm.routing import (
    COMPANION_DEFAULTS,
    COMPANION_ROUTES,
    INHERIT_COMPANION_MODEL,
    route_chain,
)
from cognis.store.models import (
    Agent,
    InferenceBinding,
    InferenceRoute,
    ModelRouting,
    Session,
    SystemAgentOverride,
)


class _Keep:
    """Marker: leave a stored value unchanged."""


KEEP = _Keep()


@dataclass(frozen=True)
class NamedRoute:
    route_id: str
    owner: str
    revision: int
    config: NamedRouteConfig
    # Grade and auto/pinned maintenance; ``None`` is a pinned custom route.
    selection: dict[str, Any] | None = None


@dataclass(frozen=True)
class RoleSelection:
    model: str
    provider_id: str | None
    owner: str
    reasoning_effort: str | None
    # Scope the binding's named route resolves in: where the binding was configured,
    # so a user's same-named private route cannot replace an admin's global binding.
    # A grade (``cognis/<grade>``) resolves in the acting person's scope when a plan
    # of theirs made that grade (``InferenceRouteStore.role``).
    binding_owner: str


async def write_route(
    session: AsyncSession,
    *,
    route_id: str,
    owner: str,
    revision: int,
    values: dict[str, Any],
) -> bool:
    """The one write of a route row: only while ``owner`` and ``revision`` still match.

    The row gets revision ``revision + 1``. Returns ``False``, writing nothing, when
    someone else changed, moved or deleted the row since ``revision`` was read.
    """
    result = await session.execute(
        update(InferenceRoute)
        .where(
            InferenceRoute.route_id == route_id,
            InferenceRoute.owner_email == owner,
            InferenceRoute.revision == revision,
        )
        .values(**values, revision=revision + 1)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount == 1


async def delete_route(session: AsyncSession, *, route_id: str, owner: str, revision: int) -> bool:
    """Delete a route row under the same owner and revision condition as ``write_route``."""
    result = await session.execute(
        delete(InferenceRoute)
        .where(
            InferenceRoute.route_id == route_id,
            InferenceRoute.owner_email == owner,
            InferenceRoute.revision == revision,
        )
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount == 1


class InferenceRouteStore:
    """No inference or external I/O runs inside these short DB operations."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def list(self, owner: str) -> list[NamedRoute]:
        """List visible routes, with private names shadowing global names."""
        async with self.sessions() as session:
            rows = list(
                (
                    await session.scalars(
                        select(InferenceRoute)
                        .where(InferenceRoute.owner_email.in_({owner, SYSTEM_USER_EMAIL}))
                        .order_by(
                            (InferenceRoute.owner_email == SYSTEM_USER_EMAIL).asc(),
                            InferenceRoute.name,
                        )
                    )
                ).all()
            )
        result: dict[str, NamedRoute] = {}
        for row in rows:
            result.setdefault(row.name, self._route(row))
        return list(result.values())

    async def get(self, reference: str, owner: str) -> NamedRoute:
        """Resolve only an authorized named reference, without admin bypass."""
        if not reference.startswith("cognis/"):
            raise ValueError("Expected a cognis/<name> route")
        name = reference.removeprefix("cognis/")
        routes = await self.list(owner)
        for route in routes:
            if route.config.name == name:
                return route
        raise ValueError("Unknown or unavailable inference route")

    async def save(
        self,
        config: NamedRouteConfig,
        *,
        owner: str,
        current_owner: str | None = None,
        route_id: str | None = None,
        expected_revision: int | None = None,
        selection: dict[str, Any] | None | _Keep = KEEP,
    ) -> NamedRoute:
        """Create or compare-and-swap an owner-scoped validated route.

        ``current_owner`` names the stored owner when an update moves the route
        to ``owner``; it defaults to ``owner``. ``selection`` replaces the stored
        selection unless it is ``KEEP``.
        """
        async with self.sessions() as session:
            if route_id is None:
                row = InferenceRoute(
                    route_id=f"iroute_{uuid.uuid4().hex}",
                    owner_email=owner,
                    name=config.name,
                    revision=1,
                    config=config.model_dump(mode="json"),
                    selection=None if isinstance(selection, _Keep) else selection,
                )
                session.add(row)
                await session.flush()
                result = self._route(row)
            else:
                if expected_revision is None:
                    raise ValueError("An expected revision is required")
                current_owner = current_owner or owner
                current = await session.get(InferenceRoute, route_id)
                if current is None or current.owner_email != current_owner:
                    raise ValueError("Inference route not found or not owned")
                # Narrowing a global route to one user removes it for everyone else.
                if current.name != config.name or (
                    current_owner == SYSTEM_USER_EMAIL and owner != SYSTEM_USER_EMAIL
                ):
                    await self.assert_unreferenced(session, current)
                if not await write_route(
                    session,
                    route_id=route_id,
                    owner=current_owner,
                    revision=expected_revision,
                    values={
                        "owner_email": owner,
                        "name": config.name,
                        "config": config.model_dump(mode="json"),
                        **({} if isinstance(selection, _Keep) else {"selection": selection}),
                    },
                ):
                    raise ValueError("Inference route changed or is not owned by this user")
                result = NamedRoute(
                    route_id,
                    owner,
                    expected_revision + 1,
                    config,
                    current.selection if isinstance(selection, _Keep) else selection,
                )
            await session.commit()
            return result

    @staticmethod
    async def assert_unreferenced(session: AsyncSession, route: InferenceRoute) -> None:
        """Do not orphan configured consumers or active session affinity."""
        reference = f"cognis/{route.name}"
        private_owners = set(
            await session.scalars(
                select(InferenceRoute.owner_email).where(
                    InferenceRoute.name == route.name,
                    InferenceRoute.owner_email != SYSTEM_USER_EMAIL,
                )
            )
        )

        def resolves_to_route(owner: str) -> bool:
            if route.owner_email != SYSTEM_USER_EMAIL:
                return owner == route.owner_email
            return owner not in private_owners

        role_owners = await session.scalars(
            select(ModelRouting.owner_email).where(ModelRouting.model == reference)
        )
        if any(resolves_to_route(owner) for owner in role_owners):
            raise ValueError("Route is referenced by model routing; replace it first")
        if await session.scalar(
            select(InferenceBinding.binding_key)
            .where(InferenceBinding.reference == route.route_id)
            .limit(1)
        ):
            raise ValueError("Route has session bindings; retain its name")
        override_owners = await session.scalars(
            select(Session.user_email).where(
                Session.model_override == reference,
                Session.status.in_(("active", "idle")),
            )
        )
        if any(resolves_to_route(owner) for owner in override_owners):
            raise ValueError("Route is selected by a live session; switch its model first")

        def contains(value: Any) -> bool:
            if isinstance(value, dict):
                return any(contains(item) for item in value.values())
            if isinstance(value, list):
                return any(contains(item) for item in value)
            return isinstance(value, str) and value == reference

        for columns in (
            (Agent.owner_email, Agent.llm_config, Agent.agent_profiles),
            (
                SystemAgentOverride.owner_email,
                SystemAgentOverride.llm_config_override,
                SystemAgentOverride.agent_profiles_override,
            ),
        ):
            for row in await session.execute(select(*columns)):
                if resolves_to_route(row[0]) and any(contains(value) for value in row[1:]):
                    raise ValueError("Route is referenced by an agent; replace it first")

    async def role(self, role: str, owner: str) -> RoleSelection | None:
        """Resolve companion restrictions and effort inheritance in one place.

        ``owner`` is the person the request runs for. A binding to ``cognis/<grade>``
        uses ``owner``'s grade when a plan of theirs made it (selection kind
        ``grade``); a route they named so by hand never takes over role traffic. A role
        without any binding whose model Cognis chooses from a grade (``GRADE_ROLES``)
        uses that grade by the same rule when ``owner`` or the instance has it: a
        person's own grades serve their work even on an instance without grades of its
        own, where no binding exists.
        """
        global_only = role in {*COMPANION_DEFAULTS, *COMPANION_ROUTES}
        if global_only:
            owner = SYSTEM_USER_EMAIL
        owners = list(dict.fromkeys([owner, SYSTEM_USER_EMAIL]))
        reasoning: str | None = None
        selected: ModelRouting | None = None
        async with self.sessions() as session:
            for candidate in route_chain(role):
                for route_owner in owners:
                    row = (
                        await session.scalars(
                            select(ModelRouting).where(
                                ModelRouting.owner_email == route_owner,
                                ModelRouting.task_type == candidate,
                            )
                        )
                    ).one_or_none()
                    if row is None:
                        continue
                    if reasoning is None:
                        reasoning = (row.config or {}).get("reasoning_effort")
                    if selected is None and row.model != INHERIT_COMPANION_MODEL:
                        selected = row
                    break
        if selected is None:
            if global_only:
                raise ValueError("Configure global companion models in Settings → Routing")
            choice = GRADE_ROLES.get(role)
            if choice is None:
                return None
            grade, effort = choice
            scope = await self._grade_scope(grade, owner)
            if scope is None:
                return None
            return RoleSelection(f"cognis/{grade}", None, owner, reasoning or effort, scope)
        binding_owner = selected.owner_email
        bound = (selected.model or "").removeprefix("cognis/")
        if not global_only and selected.model == f"cognis/{bound}" and bound in GRADES:
            binding_owner = await self._grade_scope(bound, owner) or binding_owner
        return RoleSelection(selected.model, selected.provider_id, owner, reasoning, binding_owner)

    async def _grade_scope(self, grade: str, owner: str) -> str | None:
        """Where ``grade`` resolves for ``owner``'s role traffic, if it exists at all.

        ``owner``'s own grade counts only when a plan made it (selection kind
        ``grade``); otherwise the instance's grade, if there is one.
        """
        async with self.sessions() as session:
            rows = await session.execute(
                select(InferenceRoute.owner_email, InferenceRoute.selection).where(
                    InferenceRoute.name == grade,
                    InferenceRoute.owner_email.in_({owner, SYSTEM_USER_EMAIL}),
                )
            )
            scopes = {
                row_owner
                for row_owner, selection in rows
                if row_owner == SYSTEM_USER_EMAIL
                or (isinstance(selection, dict) and selection.get("kind") == "grade")
            }
        if owner in scopes:
            return owner
        return SYSTEM_USER_EMAIL if SYSTEM_USER_EMAIL in scopes else None

    @staticmethod
    def _route(row: InferenceRoute) -> NamedRoute:
        return NamedRoute(
            row.route_id,
            row.owner_email,
            row.revision,
            NamedRouteConfig.model_validate(row.config),
            row.selection,
        )
