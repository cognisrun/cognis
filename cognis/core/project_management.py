"""Shared project management operations for REST and native tools.

Grant transitions and inbox entries commit together under the resource share
lock. Post-commit publication is only a hint; retries never duplicate a grant or
notification. Avatar sources remain private; projects receive their own snapshot.

People on other instances are added, changed and removed with the same operations. Their
grants belong to the federation (``cognis.core.federation.grants``), which also tells them.
"""

from __future__ import annotations

from typing import Any, Literal

from sqlalchemy import false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.avatar_images import AvatarImageError, snapshot_avatar_image
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.grants import ACTIVE, FederationGrant
from cognis.core.federation.people import PeopleDirectory
from cognis.core.federation.projects import ROLES, project_resource
from cognis.core.federation.sharing import FederationSharing
from cognis.core.inbox import stage_share_notification
from cognis.core.project_access import normalize_project_role, resolve_project_role, role_satisfies
from cognis.store.models import Agent, ProjectAgentRow, User
from cognis.store.project_queries import (
    get_project_agent,
    list_active_project_grants,
    update_project_grant_permission,
    upsert_project_agent,
)
from cognis.store.queries import (
    create_project_grant,
    get_active_project_grant,
    get_active_user,
    get_project,
    get_project_grant,
    get_user,
    list_project_grants,
    lock_resource_share_transition,
    revoke_project_grant,
)
from cognis.store.usernames import (
    RemotePersonError,
    names_remote_person,
    person_email,
    username_query,
)

REMOTE_GRANT_PREFIX = "fgr_"


class ProjectManagementError(ValueError):
    """A safe, transport-independent project operation error."""

    def __init__(self, message: str, status: int = 400, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code or {
            403: "forbidden",
            404: "not_found",
            409: "conflict",
        }.get(status, "validation_error")


async def require_project(session: AsyncSession, project_id: str, actor: str, required: str) -> Any:
    """Resolve project access without an admin bypass."""
    project = await get_project(session, project_id)
    role = (await resolve_project_role(session, project, actor)).role
    if role is None:
        raise ProjectManagementError("Project not found", 404)
    if not role_satisfies(role, required):
        raise ProjectManagementError("Project permission is insufficient", 403)
    if required in {"manage", "share"}:
        user = await get_user(session, actor)
        if user is None or not user.is_active or user.role == "viewer":
            raise ProjectManagementError("User may not manage projects", 403)
    return project


class ProjectManagementService:
    """Own project sharing, source validation, and recipient discovery."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        inbox_service: Any | None = None,
        artifact_store: Any | None = None,
        workflow_registry: Any | None = None,
        remote_people: PeopleDirectory | None = None,
        sharing: FederationSharing | None = None,
    ) -> None:
        """``sharing`` lets projects be shared with the people that ``remote_people`` finds."""
        self.session_factory = session_factory
        self.inbox_service = inbox_service
        self.artifact_store = artifact_store
        self.workflow_registry = workflow_registry
        self.remote_people = sharing.people if sharing is not None else remote_people
        self.sharing = sharing

    async def list_grants(self, project_id: str, actor: str) -> list[Any]:
        """Owners see grant history; other readers see active membership."""
        async with self.session_factory() as session:
            project = await require_project(session, project_id, actor, "view")
            return (
                await list_project_grants(session, project_id)
                if project.owner_email == actor
                else await list_active_project_grants(session, project_id)
            )

    async def remote_grants(
        self, session: AsyncSession, project: Any, actor: str
    ) -> list[FederationGrant]:
        """List the people on other instances, by the rule of :meth:`list_grants`.

        For somebody whose access to the project was checked.
        """
        if self.sharing is None:
            return []
        grants = await self.sharing.grants.list_grants(
            session, owner_email=project.owner_email, resource=project_resource(project.project_id)
        )
        if project.owner_email == actor:
            return grants
        return [grant for grant in grants if grant.status == ACTIVE]

    async def allow_remote_members(
        self, project_id: str, agent_id: str, actor: str, *, allowed: bool
    ) -> tuple[ProjectAgentRow, Agent]:
        """Let members on other instances use an agent in somebody else's project, or stop it.

        The agent's owner decides, whatever their role in the project is by now: it works on
        their executors and at their expense. In a project of their own they decide by adding
        the person.
        """
        async with self.session_factory() as session:
            await lock_resource_share_transition(
                session, resource_type="project", resource_id=project_id
            )
            assignment = await get_project_agent(session, project_id, agent_id)
            agent = await session.get(Agent, agent_id)
            if assignment is None or agent is None or agent.owner_email != actor:
                raise ProjectManagementError("Project agent not found", 404)
            if allowed and not assignment.shared_with_members:
                raise ProjectManagementError(
                    "Share the agent with the members of the project first.", 409
                )
            assignment = await upsert_project_agent(
                session,
                project_id=project_id,
                agent_id=agent_id,
                added_by=actor,
                shared_with_remote_members=allowed,
            )
            await session.commit()
            await session.refresh(assignment)
        return assignment, agent

    async def leave(
        self, project_id: str, actor: str, *, make_private: bool = False
    ) -> dict[str, Any]:
        """Leave a shared project atomically, optionally privatizing authored work."""
        from cognis.store.project_queries import (
            make_author_project_resources_private,
            revoke_active_project_grants_for_user,
        )

        async with self.session_factory() as session:
            await lock_resource_share_transition(
                session, resource_type="project", resource_id=project_id
            )
            project = await require_project(session, project_id, actor, "view")
            if project.owner_email == actor:
                raise ProjectManagementError("The project owner cannot leave the project", 409)
            made_private = (
                await make_author_project_resources_private(session, project_id, actor)
                if make_private
                else 0
            )
            revoked = await revoke_active_project_grants_for_user(session, project_id, actor)
            await session.commit()
        return {"ok": revoked > 0, "made_private": made_private}

    async def find_recipients(
        self, project_id: str, actor: str, query: str
    ) -> list[dict[str, Any]]:
        """Return bounded recipient identities, not an admin directory.

        People here come first. Then, while federation is active, people on other instances
        that this one knows or that an exact handle names; those have a ``target_ref``
        instead of an email.
        """
        query = query.strip()
        if self.remote_people is not None:
            query = await self.remote_people.local_query(query)
        username = username_query(query)
        # A short "@al" can name one person exactly; it never searches names.
        fuzzy = len(query) >= 3
        if len(query) > 254 or not (fuzzy or (username and query.startswith("@"))):
            raise ProjectManagementError("Recipient query must contain 3..254 characters")
        async with self.session_factory() as session:
            await require_project(session, project_id, actor, "share")
            rows = (
                await session.execute(
                    select(User.email, User.name, User.username)
                    .where(
                        User.is_active.is_(True),
                        User.role != "system",
                        User.email != actor,
                        or_(
                            func.lower(User.email) == query.lower(),
                            # Exact like the email: usernames often repeat its local part.
                            User.username == username if username else false(),
                            func.lower(User.name).contains(query.lower(), autoescape=True)
                            if fuzzy
                            else false(),
                        ),
                    )
                    .order_by(User.email)
                    .limit(20)
                )
            ).all()
        found: list[dict[str, Any]] = [
            {"email": row.email, "name": row.name, "username": row.username} for row in rows
        ]
        if self.remote_people is None or len(found) >= 20:
            return found
        remote = await self.remote_people.search(query, limit=20 - len(found))
        if remote.lookup == "unreachable" and not remote.people and not found:
            raise ProjectManagementError(
                "The other Cognis instance cannot be reached at the moment", 503
            )
        return found + [person.model_dump(exclude_none=True) for person in remote.people]

    async def change_grant(
        self,
        project_id: str,
        actor: str,
        *,
        grantee_email: str | None = None,
        grant_id: str | None = None,
        permission: str | None = None,
        note: str | None = None,
        revoke: bool = False,
        conflict_on_existing: bool = False,
    ) -> Any:
        """Create, update, or revoke sharing with retry-safe notifications.

        Returns a ``ProjectGrantRow``, or a :class:`FederationGrant` for a person on another
        instance. ``grantee_email`` can be the handle of such a person, which is looked up
        there, so hold no database session.
        """
        role = normalize_project_role(permission)
        if not revoke and role not in {"viewer", "member", "manager"}:
            raise ProjectManagementError("Permission must be viewer, member, or manager")
        if self.sharing is not None:
            if grant_id is None:
                grantee_email = await self.sharing.people.local_query((grantee_email or "").strip())
            if (grant_id or "").startswith(REMOTE_GRANT_PREFIX) or (
                grant_id is None and names_remote_person(grantee_email or "")
            ):
                return await self._change_remote_grant(
                    self.sharing,
                    project_id,
                    actor,
                    person=grantee_email,
                    grant_id=grant_id,
                    role=None if revoke else role,
                    conflict_on_existing=conflict_on_existing,
                )
        notice = None
        change: Literal["shared", "updated", "revoked"] | None
        async with self.session_factory() as session:
            if not await lock_resource_share_transition(
                session, resource_type="project", resource_id=project_id
            ):
                raise ProjectManagementError("Project not found", 404)
            project = await require_project(session, project_id, actor, "share")
            if grant_id is not None:
                grant = await get_project_grant(session, grant_id)
                if grant is None or grant.project_id != project_id:
                    raise ProjectManagementError("Project grant not found", 404)
                if revoke:
                    change = "revoked" if grant.revoked_at is None else None
                    if change:
                        await revoke_project_grant(session, grant_id)
                else:
                    if grant.revoked_at is not None:
                        raise ProjectManagementError("Project grant not found", 404)
                    if grant.grantee_user_email and not await get_active_user(
                        session, grant.grantee_user_email
                    ):
                        raise ProjectManagementError(
                            "Share recipient is disabled; the grant can only be revoked", 409
                        )
                    change = "updated" if normalize_project_role(grant.permission) != role else None
                    if change:
                        await update_project_grant_permission(session, grant_id, str(role))
            else:
                try:
                    email = await person_email(session, grantee_email or "")
                except RemotePersonError as exc:
                    raise ProjectManagementError(str(exc), exc.status, exc.code) from exc
                if await get_active_user(session, email) is None:
                    raise ProjectManagementError("Share recipient is unavailable")
                if email == project.owner_email:
                    raise ProjectManagementError("The project owner already has access")
                grant = await get_active_project_grant(session, project_id, email)
                if grant is not None:
                    if conflict_on_existing:
                        raise ProjectManagementError("User already has access to this project", 409)
                    if normalize_project_role(grant.permission) != role:
                        raise ProjectManagementError(
                            "Recipient already has access; update the existing grant explicitly",
                            409,
                        )
                    change = None
                else:
                    grant = await create_project_grant(
                        session,
                        project_id=project_id,
                        granted_by=actor,
                        grantee_user_email=email,
                        permission=str(role),
                        note=note,
                    )
                    change = "shared"
            if change:
                notice = stage_share_notification(
                    session,
                    recipient=grant.grantee_user_email,
                    actor=actor,
                    resource_type="project",
                    resource_id=project_id,
                    resource_name=project.name,
                    change=change,
                )
            await session.commit()
            await session.refresh(grant)
        if self.inbox_service is not None:
            await self.inbox_service.publish(notice)
        return grant

    async def _change_remote_grant(
        self,
        sharing: FederationSharing,
        project_id: str,
        actor: str,
        *,
        person: str | None,
        grant_id: str | None,
        role: str | None,
        conflict_on_existing: bool,
    ) -> FederationGrant:
        """Add a person on another instance, change their role, or remove them (no role)."""
        async with self.session_factory() as session:
            await require_project(session, project_id, actor, "share")
        if role is not None and role not in ROLES:
            raise ProjectManagementError(
                "People on other Cognis instances can be viewer or member. Managing a project "
                "needs an account on this instance.",
                422,
                "remote_manager_unsupported",
            )
        resource = project_resource(project_id)
        try:
            target_ref = await sharing.target_of(person or "") if grant_id is None else None
            async with self.session_factory() as session:
                grants = await sharing.grants.list_grants(
                    session, owner_email=actor, resource=resource
                )
                if target_ref is None:
                    grant = next((item for item in grants if item.grant_id == grant_id), None)
                    if grant is None or (role is not None and grant.status != ACTIVE):
                        raise ProjectManagementError("Project grant not found", 404)
                    if role is None:
                        await sharing.grants.revoke(
                            session, owner_email=actor, grant_id=grant.grant_id
                        )
                    elif grant.capabilities != [role]:
                        await sharing.grants.change(
                            session,
                            owner_email=actor,
                            grant_id=grant.grant_id,
                            expected_version=grant.version,
                            capabilities=[role],
                        )
                    changed = grant.grant_id
                else:
                    existing = await sharing.grants.active(session, resource, target_ref)
                    if existing is None:
                        created = await sharing.grants.create(
                            session,
                            owner_email=actor,
                            resource=resource,
                            target_ref=target_ref,
                            capabilities=[str(role)],
                        )
                        changed = created.grant_id
                    elif conflict_on_existing or existing.capabilities != [role]:
                        raise ProjectManagementError(
                            "Recipient already has access; update the existing grant explicitly",
                            409,
                        )
                    else:
                        changed = existing.grant_id
                await session.commit()
                return next(
                    item
                    for item in await sharing.grants.list_grants(
                        session, owner_email=actor, resource=resource
                    )
                    if item.grant_id == changed
                )
        except FederationSharingError as exc:
            raise ProjectManagementError(str(exc), exc.status, exc.code) from exc

    async def require_workflow(self, workflow_id: str, project_id: str | None, actor: str) -> None:
        """Use the same workflow ownership rule for every project transport."""
        if self.workflow_registry is None:
            raise ProjectManagementError("Workflow registry is unavailable")
        workflow = await self.workflow_registry.get(
            workflow_id, owner_email=actor, project_id=project_id
        )
        if workflow is None or (
            not getattr(workflow, "is_system", False)
            and getattr(workflow, "owner_email", None) != actor
        ):
            raise ProjectManagementError("Workflow not found", 404)

    async def avatar_snapshot(
        self,
        content_ref: str,
        *,
        actor: str,
        project_owner: str,
        runtime_metadata: dict[str, Any] | None = None,
    ) -> str:
        """Validate authorized image bytes and create a project-owned snapshot."""
        try:
            return await snapshot_avatar_image(
                self.session_factory,
                self.artifact_store,
                content_ref,
                actor=actor,
                owner=project_owner,
                runtime_metadata=runtime_metadata,
            )
        except AvatarImageError as exc:
            raise ProjectManagementError(str(exc), exc.status) from exc
