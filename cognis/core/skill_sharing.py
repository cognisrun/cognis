"""Share skills with people, projects or the whole instance.

Transport-neutral owner of skill share rules, used by the REST routes and the
``skill_share`` agent tool. A share grants read and use only, never edit.
Callers commit the session after a successful mutation.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.project_access import (
    resolve_project_role,
    resolve_project_role_by_id,
    role_satisfies,
)
from cognis.core.skill_access import list_readable_skills
from cognis.models.skill import ProjectSkill, SkillShare
from cognis.store.models import ProjectRow, SkillRow, SkillShareRow, User
from cognis.store.queries import lock_project, lock_skill, lock_user
from cognis.store.usernames import RemotePersonError, person_email, usernames_by_email

SKILL_SHARE_AUDIENCES = ("user", "project", "instance")
_EVERYONE_LABEL = "Everyone"


class SkillSharingError(Exception):
    """A refused share operation; ``status`` and ``code`` are API-safe."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def _not_found() -> SkillSharingError:
    return SkillSharingError(404, "not_found", "Skill not found")


def _package_skill() -> SkillSharingError:
    # Package skill shares project the package's audiences; only the package
    # service writes and revokes them.
    return SkillSharingError(
        409,
        "package_skill",
        "This skill comes from an app. Change who can use it from the app instead.",
    )


async def _actor(session: AsyncSession, email: str, *, mutation: bool) -> User:
    user = await session.get(User, email)
    if user is None or not user.is_active:
        raise SkillSharingError(403, "forbidden", "Unknown or disabled user")
    if mutation and user.role == "viewer":
        raise SkillSharingError(403, "forbidden", "Viewer accounts are read-only")
    return user


async def _readable_skill(session: AsyncSession, skill_id: str, actor_email: str) -> SkillRow:
    # An agent's tool call reads in its work project, like the skill tools do.
    rows = await list_readable_skills(session, actor_email=actor_email, skill_id=skill_id)
    if not rows:
        raise _not_found()
    return rows[0]


async def _manages_project(session: AsyncSession, project_id: str | None, email: str) -> bool:
    _, resolution = await resolve_project_role_by_id(session, project_id, email)
    return role_satisfies(resolution.role, "manage")


async def _active_shares(session: AsyncSession, skill_id: str) -> list[SkillShareRow]:
    return list(
        await session.scalars(
            sa.select(SkillShareRow)
            .where(SkillShareRow.skill_id == skill_id, SkillShareRow.revoked_at.is_(None))
            .order_by(SkillShareRow.granted_at, SkillShareRow.share_id)
        )
    )


async def _to_models(session: AsyncSession, rows: list[SkillShareRow]) -> list[SkillShare]:
    users = {row.audience_id for row in rows if row.audience_type == "user" and row.audience_id}
    projects = {
        row.audience_id for row in rows if row.audience_type == "project" and row.audience_id
    }
    user_names = (
        dict(
            (await session.execute(sa.select(User.email, User.name).where(User.email.in_(users))))
            .tuples()
            .all()
        )
        if users
        else {}
    )
    usernames = await usernames_by_email(session, users)
    project_names = (
        dict(
            (
                await session.execute(
                    sa.select(ProjectRow.project_id, ProjectRow.name).where(
                        ProjectRow.project_id.in_(projects)
                    )
                )
            )
            .tuples()
            .all()
        )
        if projects
        else {}
    )

    def label(row: SkillShareRow) -> str:
        if row.audience_type == "instance":
            return _EVERYONE_LABEL
        audience_id = row.audience_id or ""
        names = user_names if row.audience_type == "user" else project_names
        return names.get(audience_id) or audience_id

    return [
        SkillShare.model_validate(
            {
                "share_id": row.share_id,
                "skill_id": row.skill_id,
                "audience_type": row.audience_type,
                "audience_id": row.audience_id,
                "audience_label": label(row),
                "audience_username": (
                    usernames.get(row.audience_id or "") if row.audience_type == "user" else None
                ),
                "granted_by": row.granted_by,
                "granted_at": row.granted_at,
            }
        )
        for row in rows
    ]


async def list_skill_shares(
    session: AsyncSession, skill_id: str, actor_email: str
) -> list[SkillShare]:
    """Active shares of a skill the actor may see.

    The owner sees all of them, an admin the instance shares, and a project
    manager or owner the shares with their projects.
    """

    user = await _actor(session, actor_email, mutation=False)
    skill = await session.get(SkillRow, skill_id)
    if skill is None:
        raise _not_found()
    shares = await _active_shares(session, skill_id)
    if skill.owner_email != actor_email:
        relevant: list[SkillShareRow] = []
        for share in shares:
            if (share.audience_type == "instance" and user.role == "admin") or (
                share.audience_type == "project"
                and await _manages_project(session, share.audience_id, actor_email)
            ):
                relevant.append(share)
        if not relevant:
            raise _not_found()
        shares = relevant
    return await _to_models(session, shares)


async def add_skill_share(
    session: AsyncSession,
    skill_id: str,
    audience_type: str,
    audience_id: str | None,
    actor_email: str,
) -> SkillShare:
    """Share the actor's own skill; re-adding an active share returns it."""

    user = await _actor(session, actor_email, mutation=True)
    skill = await _readable_skill(session, skill_id, actor_email)
    if skill.package_id is not None:
        raise _package_skill()
    if skill.owner_email is None:
        raise SkillSharingError(
            409,
            "skill_already_global",
            "System and instance skills are already available to everyone",
        )
    if skill.owner_email != actor_email:
        raise SkillSharingError(403, "forbidden", "Only the skill owner can share it")
    audience_id = (audience_id or "").strip() or None
    # Audience rows are read under lock: user purge and project deletion take the
    # same lock before sweeping shares, so a share cannot slip in behind them.
    if audience_type == "user":
        try:
            audience_id = await person_email(session, audience_id) if audience_id else None
        except RemotePersonError as exc:
            raise SkillSharingError(exc.status, exc.code, str(exc)) from exc
        # No-key lock: two people sharing with each other at once each insert
        # a row whose granted_by checks the other's locked user row.
        target = await lock_user(session, audience_id, no_key=True) if audience_id else None
        if target is None or not target.is_active or target.email == skill.owner_email:
            raise SkillSharingError(
                422, "validation_error", "Share with an active user other than the owner"
            )
    elif audience_type == "project":
        project = await lock_project(session, audience_id) if audience_id else None
        resolution = await resolve_project_role(session, project, actor_email)
        if project is None or resolution.role is None:
            raise SkillSharingError(404, "not_found", "Project not found")
        if not role_satisfies(resolution.role, "manage"):
            raise SkillSharingError(
                403, "forbidden", "Sharing with a project needs the manager or owner role"
            )
    elif audience_type == "instance":
        if audience_id is not None:
            raise SkillSharingError(422, "validation_error", "An instance share has no audience_id")
        if user.role != "admin":
            raise SkillSharingError(403, "forbidden", "Only an admin can share with everyone")
    else:
        raise SkillSharingError(
            422, "validation_error", f"audience_type must be one of {SKILL_SHARE_AUDIENCES}"
        )

    def active() -> sa.Select[tuple[SkillShareRow]]:
        return sa.select(SkillShareRow).where(
            SkillShareRow.skill_id == skill_id,
            SkillShareRow.audience_type == audience_type,
            sa.func.coalesce(SkillShareRow.audience_id, "") == (audience_id or ""),
            SkillShareRow.revoked_at.is_(None),
        )

    # The skill lock serializes concurrent shares of this skill, so the check
    # below cannot race another insert of the same share.
    if await lock_skill(session, skill_id) is None:
        # Deleted after the visibility read.
        raise _not_found()
    existing = await session.scalar(active())
    if existing is None:
        existing = SkillShareRow(
            share_id=f"skshr_{uuid.uuid4().hex}",
            skill_id=skill_id,
            audience_type=audience_type,
            audience_id=audience_id,
            granted_by=actor_email,
            granted_at=datetime.now(UTC),
        )
        session.add(existing)
        await session.flush()
    return (await _to_models(session, [existing]))[0]


async def remove_skill_share(
    session: AsyncSession, skill_id: str, share_id: str, actor_email: str
) -> None:
    """Revoke a share: the skill owner, a project's manager/owner, or an admin for everyone."""

    user = await _actor(session, actor_email, mutation=True)
    share = await session.scalar(
        sa.select(SkillShareRow).where(
            SkillShareRow.share_id == share_id,
            SkillShareRow.skill_id == skill_id,
            SkillShareRow.revoked_at.is_(None),
        )
    )
    skill = await session.get(SkillRow, skill_id)
    if share is None or skill is None:
        raise SkillSharingError(404, "not_found", "Share not found")
    allowed = (
        skill.owner_email == actor_email
        or (share.audience_type == "instance" and user.role == "admin")
        or (
            share.audience_type == "project"
            and await _manages_project(session, share.audience_id, actor_email)
        )
    )
    if not allowed:
        raise SkillSharingError(404, "not_found", "Share not found")
    if skill.package_id is not None:
        raise _package_skill()
    share.revoked_at = datetime.now(UTC)
    await session.flush()


async def list_project_skills(
    session: AsyncSession, project_id: str, actor_email: str
) -> list[ProjectSkill]:
    """Skills shared with a project, readable by its members (viewer or above)."""

    _, resolution = await resolve_project_role_by_id(session, project_id, actor_email)
    if not role_satisfies(resolution.role, "view"):
        raise SkillSharingError(404, "not_found", "Project not found")
    rows = await session.execute(
        sa.select(SkillRow, SkillShareRow)
        .join(SkillShareRow, SkillShareRow.skill_id == SkillRow.skill_id)
        .where(
            SkillShareRow.audience_type == "project",
            SkillShareRow.audience_id == project_id,
            SkillShareRow.revoked_at.is_(None),
        )
        .order_by(SkillRow.name, SkillRow.skill_id)
    )
    return [
        ProjectSkill(
            skill_id=skill.skill_id,
            name=skill.name,
            description=skill.description,
            owner_email=skill.owner_email,
            share_id=share.share_id,
            granted_by=share.granted_by,
            granted_at=share.granted_at,
        )
        for skill, share in rows.tuples().all()
    ]
