"""Which skills a person, or an agent acting for them, may read and use.

``skill_visibility_clause`` is the single visibility predicate; every reader of
skills goes through it. Mutations stay owner-only and never consult it: a share
grants read and use, never edit.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.content_projects import WorkProject, work_project
from cognis.core.project_access import (
    resolve_agent_use_grant,
    resolve_project_role_by_id,
    role_satisfies,
)
from cognis.runtime_context import RuntimeAccessContext, current_runtime_access_context
from cognis.store.models import SkillRow, SkillShareRow
from cognis.store.queries import get_agent


async def skill_visibility_clause(
    session: AsyncSession,
    *,
    actor_email: str,
    work_project_id: str | None,
    shared_agent_skill_ids: Collection[str] = (),
    shared_agent_owner: str | None = None,
) -> ColumnElement[bool]:
    """Return the predicate over ``SkillRow`` for skills visible to ``actor_email``.

    A skill is visible when the actor owns it; it is a system or instance skill
    (no owner, not from a package); it has an active share with the actor, with
    the whole instance, or with ``work_project_id`` while the actor has at least
    the viewer role there; or it is one of the shared agent's assigned skills.
    The project role is resolved once here, not per row.
    """

    audiences: list[ColumnElement[bool]] = [
        (SkillShareRow.audience_type == "user") & (SkillShareRow.audience_id == actor_email),
        SkillShareRow.audience_type == "instance",
    ]
    if work_project_id is not None:
        _, resolution = await resolve_project_role_by_id(session, work_project_id, actor_email)
        if role_satisfies(resolution.role, "view"):
            audiences.append(
                (SkillShareRow.audience_type == "project")
                & (SkillShareRow.audience_id == work_project_id)
            )
    visible: list[ColumnElement[bool]] = [
        SkillRow.owner_email == actor_email,
        SkillRow.owner_email.is_(None) & SkillRow.package_id.is_(None),
        sa.exists().where(
            SkillShareRow.skill_id == SkillRow.skill_id,
            SkillShareRow.revoked_at.is_(None),
            or_(*audiences),
        ),
    ]
    if shared_agent_owner is not None and shared_agent_skill_ids:
        visible.append(
            (SkillRow.owner_email == shared_agent_owner)
            & SkillRow.skill_id.in_(list(shared_agent_skill_ids))
        )
    return or_(*visible)


async def list_readable_skills(
    session: AsyncSession,
    *,
    actor_email: str,
    agent_id: str | None = None,
    skill_id: str | None = None,
    access_context: RuntimeAccessContext | None = None,
    agent_owner_email: str | None = None,
    project_id: str | None = None,
) -> list[SkillRow]:
    """List skills an agent acting for ``actor_email`` may read, in its work project.

    See ``list_readable_skills_in_work_project`` for the arguments.
    """
    rows, _, _ = await list_readable_skills_in_work_project(
        session,
        actor_email=actor_email,
        agent_id=agent_id,
        skill_id=skill_id,
        access_context=access_context,
        agent_owner_email=agent_owner_email,
        project_id=project_id,
    )
    return rows


async def list_readable_skills_in_work_project(
    session: AsyncSession,
    *,
    actor_email: str,
    agent_id: str | None = None,
    skill_id: str | None = None,
    access_context: RuntimeAccessContext | None = None,
    agent_owner_email: str | None = None,
    project_id: str | None = None,
    own_skill_ids: Collection[str] = (),
) -> tuple[list[SkillRow], set[str], dict[str, str]]:
    """Readable skills, the ids of those shared with the work project, and package pins.

    A package skill is readable only in the release the reader resolves to (see
    ``cognis.core.packages.pins``); the third item maps it to that skill version.

    The work project comes from ``access_context`` (the turn being planned) or
    the current tool call's context; work that has no session yet (a task or
    schedule being created) passes its ``project_id`` instead. A shared agent's assigned skills are added
    only under a fresh agent-use grant. ``agent_owner_email`` lets a caller that
    already knows the agent is the actor's own skip loading it. This grants no
    mutation or general artifact entitlement.

    Work for a member of the project on another instance reads only the skills of the
    project, and ``own_skill_ids``, which the agent loads as a part of its instructions.
    Work for others outside a project reads only the skills attached to the agent (see
    ``a2a_skill_limit``).
    """
    from cognis.tools.skills import extract_agent_skill_refs, is_agent_assignable_skill

    context, agent_id, scope = await _work_scope(
        session,
        actor_email=actor_email,
        agent_id=agent_id,
        access_context=access_context,
        project_id=project_id,
    )
    shared_agent_owner: str | None = None
    shared_agent_skill_ids: list[str] = []
    agent = (
        await get_agent(session, agent_id)
        if agent_id and agent_owner_email != actor_email
        else None
    )
    if (
        agent is not None
        and agent.status == "active"
        and agent.owner_email != actor_email
        and (
            context is None
            or context.agent_id != agent_id
            or not context.agent_owner_email
            or context.agent_owner_email == agent.owner_email
        )
    ):
        grant = await resolve_agent_use_grant(
            session,
            agent_id=agent.agent_id,
            user_email=actor_email,
            project_id=scope.project_id,
        )
        if grant is not None:
            shared_agent_owner = agent.owner_email
            shared_agent_skill_ids = [
                ref.skill_id
                for ref in extract_agent_skill_refs(agent)
                if ref.enabled and is_agent_assignable_skill(ref.skill_id)
            ]
    visible = await skill_visibility_clause(
        session,
        actor_email=actor_email,
        work_project_id=scope.project_id,
        shared_agent_skill_ids=shared_agent_skill_ids,
        shared_agent_owner=shared_agent_owner,
    )
    stmt = select(SkillRow).where(visible).order_by(SkillRow.name)
    if skill_id is not None:
        stmt = stmt.where(SkillRow.skill_id == skill_id)
    rows = list((await session.scalars(stmt)).all())
    from cognis.core.packages.pins import (
        configured_release,
        configured_skill_rows,
        resolve_package_skills,
    )

    configured = await configured_release(
        session, context.task_id if context is not None else None, actor_email
    )
    if configured is not None:
        extra = await configured_skill_rows(
            session,
            configured,
            exclude={row.skill_id for row in rows},
            skill_id=skill_id,
        )
        if extra:
            rows = sorted([*rows, *extra], key=lambda row: row.name)
    rows, pins = await resolve_package_skills(
        session,
        rows,
        reader=actor_email,
        work_project_id=scope.project_id,
        configured=configured,
    )
    project_skill_ids: set[str] = set()
    if scope.project_id is None or not rows:
        role = None
    else:
        _, resolution = await resolve_project_role_by_id(session, scope.project_id, actor_email)
        role = resolution.role
    if role_satisfies(role, "view"):
        project_skill_ids = set(
            await session.scalars(
                select(SkillShareRow.skill_id).where(
                    SkillShareRow.skill_id.in_([row.skill_id for row in rows]),
                    SkillShareRow.audience_type == "project",
                    SkillShareRow.audience_id == scope.project_id,
                    SkillShareRow.revoked_at.is_(None),
                )
            )
        )
    if scope.only:
        allowed = project_skill_ids.union(own_skill_ids)
        rows = [row for row in rows if row.skill_id in allowed]
    elif scope.agent_skills_only:
        limit = await _attached_skills(session, agent_id)
        rows = [row for row in rows if limit.admits(row)]
    return rows, project_skill_ids, pins


@dataclass(frozen=True)
class AttachedSkills:
    """The skills attached explicitly to one agent, for work done for others."""

    agent_skills: dict[str, Any] | None

    def admits(self, row: SkillRow) -> bool:
        """Whether ``row`` is attached to the agent itself, not to all agents."""
        from cognis.tools.skills import agent_skill_assignment

        assignment = agent_skill_assignment(
            self.agent_skills, row.skill_id, attach_to_all_agents=bool(row.auto_load)
        )
        return assignment in {"attached", "auto_loaded"}


async def a2a_skill_limit(
    session: AsyncSession,
    *,
    actor_email: str,
    access_context: RuntimeAccessContext | None = None,
) -> AttachedSkills | None:
    """The skills that work for others outside a project may use, or None for other work.

    Such work (a person on another instance, a program with an access key) runs on the
    account of the agent's owner, who can read many more skills. It gets only those attached
    to the agent itself: not those attached to all agents, not any other one of the owner. The
    stored conversation decides, never the arguments of a call. The readers in this module
    apply it by themselves; this is for callers that resolve a skill past them.
    """
    _, agent_id, scope = await _work_scope(
        session, actor_email=actor_email, agent_id=None, access_context=access_context
    )
    if not scope.agent_skills_only:
        return None
    return await _attached_skills(session, agent_id)


async def _work_scope(
    session: AsyncSession,
    *,
    actor_email: str,
    agent_id: str | None,
    access_context: RuntimeAccessContext | None,
    project_id: str | None = None,
) -> tuple[RuntimeAccessContext | None, str | None, WorkProject]:
    context = access_context or current_runtime_access_context.get()
    if context is not None and context.user_email != actor_email:
        context = None
    if agent_id is None and context is not None:
        agent_id = context.agent_id
    if project_id is not None:
        return context, agent_id, WorkProject(project_id=project_id, shared=True)
    scope = await work_project(
        session,
        user_email=actor_email,
        agent_id=agent_id,
        conversation_id=context.conversation_id if context else None,
        session_id=context.session_id if context else None,
    )
    return context, agent_id, scope


async def _attached_skills(session: AsyncSession, agent_id: str | None) -> AttachedSkills:
    agent = await get_agent(session, agent_id) if agent_id else None
    return AttachedSkills(agent.skills if agent is not None else None)
