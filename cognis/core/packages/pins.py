"""Which release of a package skill a reader resolves to (B5 Resolution).

A package skill resolves to the skill version of the reader's release, never the
skill row's head: configured work uses its configuration's pinned release;
otherwise the highest release among the reader's audiences that project the
skill to them (their got record, or a project or instance audience of a
non-executable release). A skill missing from that release does not resolve.
"""

from __future__ import annotations

from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.packages.releases import version_key
from cognis.core.project_access import resolve_project_role_by_id, role_satisfies
from cognis.models.task import TaskModel
from cognis.models.workflow import PinnedPackageRelease
from cognis.store.models import (
    DeliverableActionRun,
    PackageAudienceRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    PackageReleaseSkillRow,
    PackageVersionRow,
    SkillRow,
    StepRun,
    Task,
)


async def _starting_configuration(
    session: AsyncSession, task: Task | TaskModel
) -> PackageConfigurationRow | None:
    """The live configuration whose schedule or Rich document started ``task``."""
    if not task.source_ref:
        return None
    if task.source_type == "scheduler":
        kind, resource_id = "schedule", task.source_ref
    elif task.source_type == "deliverable_action":
        run = await session.get(DeliverableActionRun, task.source_ref)
        if run is None:
            return None
        kind, resource_id = "rich_document", run.lineage_id
    else:
        return None
    configuration: PackageConfigurationRow | None = await session.scalar(
        sa.select(PackageConfigurationRow)
        .join(
            PackageLedgerRow,
            PackageLedgerRow.configuration_id == PackageConfigurationRow.configuration_id,
        )
        .where(
            PackageLedgerRow.kind == kind,
            PackageLedgerRow.resource_id == resource_id,
            PackageConfigurationRow.status != "removed",
        )
        .limit(1)
    )
    return configuration


async def release_at_start(session: AsyncSession, task_id: str) -> PinnedPackageRelease | None:
    """The configuration's pinned release for configured work starting now (else None).

    The task queue records it in the task's pinned workflow state when the task
    starts, so an apply later in the run does not move the task to another release.
    A task starts while none of its steps has run. Step progress a schedule precheck
    hands over does not count: prechecks record no step runs.
    """
    task = await session.get(Task, task_id)
    if task is None:
        return None
    ran = await session.scalar(
        sa.select(StepRun.step_run_id).where(StepRun.task_id == task_id).limit(1)
    )
    if ran is not None:
        return None
    return await release_for(session, task)


async def release_for(session: AsyncSession, task: Task | TaskModel) -> PinnedPackageRelease | None:
    """The current release of the app whose schedule or document starts ``task``.

    A schedule precheck asks before its task exists.
    """
    configuration = await _starting_configuration(session, task)
    if configuration is None:
        return None
    return PinnedPackageRelease(
        configuration_id=configuration.configuration_id,
        package_id=configuration.package_id,
        version=configuration.package_version,
    )


async def configured_release(
    session: AsyncSession, task_id: str | None, reader: str
) -> tuple[str, str] | None:
    """``(package_id, version)`` configured work runs: the release pinned when it started.

    Configured work is a task started by one of the configuration's schedules or by
    an action of one of its Rich documents. It resolves for the configuration's
    owner while the configuration is not removed.
    """
    if task_id is None:
        return None
    task = await session.get(Task, task_id)
    if task is None:
        return None
    pinned = (task.workflow_state or {}).get("package_release")
    if pinned is not None:
        release = PinnedPackageRelease.model_validate(pinned)
        configuration = await session.get(PackageConfigurationRow, release.configuration_id)
        if (
            configuration is None
            or configuration.status == "removed"
            or configuration.owner_email != reader
        ):
            return None
        return release.package_id, release.version
    # Tasks started before the start pin existed: the configuration's current pin.
    configuration = await _starting_configuration(session, task)
    if configuration is None or configuration.owner_email != reader:
        return None
    return configuration.package_id, configuration.package_version


async def configured_skill_rows(
    session: AsyncSession,
    configured: tuple[str, str],
    *,
    exclude: set[str],
    skill_id: str | None = None,
) -> list[SkillRow]:
    """The pinned release's skills, which configured work reads whatever its shares say.

    Shares follow the audience's current release, so a skill a later release dropped
    has no share left while the configuration still runs the release that has it.
    """
    stmt = (
        sa.select(SkillRow)
        .join(PackageReleaseSkillRow, PackageReleaseSkillRow.skill_id == SkillRow.skill_id)
        .where(
            PackageReleaseSkillRow.package_id == configured[0],
            PackageReleaseSkillRow.version == configured[1],
        )
    )
    if exclude:
        stmt = stmt.where(SkillRow.skill_id.not_in(exclude))
    if skill_id is not None:
        stmt = stmt.where(SkillRow.skill_id == skill_id)
    return list(await session.scalars(stmt))


async def _reader_release(
    session: AsyncSession, package_id: str, reader: str, work_project_id: str | None
) -> str | None:
    audiences = list(
        await session.scalars(
            sa.select(PackageAudienceRow).where(
                PackageAudienceRow.package_id == package_id,
                PackageAudienceRow.removed_at.is_(None),
            )
        )
    )
    in_project: bool | None = None
    best: str | None = None
    for audience in audiences:
        if audience.audience_type == "user":
            if audience.audience_ref != reader:
                continue
        elif audience.audience_type == "project":
            if audience.audience_ref != work_project_id or work_project_id is None:
                continue
            if in_project is None:
                _, resolution = await resolve_project_role_by_id(session, work_project_id, reader)
                in_project = role_satisfies(resolution.role, "view")
            if not in_project:
                continue
        release = await session.get(PackageVersionRow, (package_id, audience.version))
        if release is None:
            continue
        if release.executable and audience.audience_type != "user":
            continue
        if best is None or version_key(audience.version) > version_key(best):
            best = audience.version
    return best


async def resolve_package_skills(
    session: AsyncSession,
    rows: Iterable[SkillRow],
    *,
    reader: str,
    work_project_id: str | None,
    configured: tuple[str, str] | None,
) -> tuple[list[SkillRow], dict[str, str]]:
    """Resolve the package skills among the shared ``rows`` to their reader's release.

    A package skill exists for its reader only in the release the reader resolves
    to (``configured``, the task's ``configured_release``, else the newest release
    of an audience covering the reader); a release without the skill leaves it
    unavailable, whatever share made the row visible. Returns ``rows`` without the
    unavailable ones, and the pinned version ID of each package skill kept.
    """
    rows = list(rows)
    by_package: dict[str, list[str]] = {}
    for row in rows:
        if row.package_id is not None:
            by_package.setdefault(row.package_id, []).append(row.skill_id)
    if not by_package:
        return rows, {}
    pins: dict[str, str] = {}
    for package_id, skill_ids in by_package.items():
        if configured is not None and configured[0] == package_id:
            version: str | None = configured[1]
        else:
            version = await _reader_release(session, package_id, reader, work_project_id)
        if version is None:
            continue
        for skill_id, version_id in await session.execute(
            sa.select(
                PackageReleaseSkillRow.skill_id, PackageReleaseSkillRow.skill_version_id
            ).where(
                PackageReleaseSkillRow.package_id == package_id,
                PackageReleaseSkillRow.version == version,
                PackageReleaseSkillRow.skill_id.in_(skill_ids),
            )
        ):
            pins[str(skill_id)] = str(version_id)
    return [row for row in rows if row.package_id is None or row.skill_id in pins], pins
