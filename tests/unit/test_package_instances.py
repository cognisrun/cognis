"""Instance packages end to end against a real store (B3-B6 service layer).

Archives are packed with the B1/B2 packer from a synthetic package
(tests/unit/instance_package_fixtures.py). Every test runs on SQLite and, with
``COGNIS_TEST_POSTGRES_URL``, on PostgreSQL.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackagePlanRequest
from cognis.core.artifact_revisions import ContentActor, write_artifact_document
from cognis.core.invariants.package_releases import reap_withdrawn_release_payloads
from cognis.core.packages import releases
from cognis.core.packages.audiences import PackageLifecycle
from cognis.core.packages.live import LiveReader
from cognis.core.packages.planner import PackageError
from cognis.core.packages.service import PackageRuntime, PackageService
from cognis.core.skill_access import list_readable_skills_in_work_project
from cognis.core.skill_sharing import SkillSharingError, add_skill_share
from cognis.core.user_deletion import UserDeletionError, delete_user_data
from cognis.core.workflow_step_scope import AGENT_COMPOSED, OWNER_DELEGATED
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.models import (
    ArtifactRecordRow,
    PackageAudienceRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    PackagePlanRow,
    PackagePublisherRow,
    PackageVersionRow,
    ProjectAgentRow,
    ProjectGrantRow,
    ProjectRow,
    Schedule,
    ScheduleFireRow,
    SkillRow,
    SkillShareRow,
    SkillVersionRow,
    Task,
    User,
)
from cognis.store.queries import (
    create_project,
    create_project_grant,
    create_skill,
    create_task,
    get_deliverable_lineage_head,
    update_project,
    upsert_user_ui_state,
)
from tests.unit.instance_package_fixtures import PACKAGE_ID, SKILL_ID, notes_release
from tests.unit.package_env import ATLAS, BROOK, OTHER, OWNER, VIEWER, PackageEnv, package_env

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
PUBLISHER = OWNER  # alice publishes local.alice.notes


@pytest.fixture(autouse=True)
def _cold_release_cache() -> None:
    releases._cache.clear()


async def upload(
    env: PackageEnv, data: bytes, owner: str = PUBLISHER, supersedes: str | None = None
) -> str:
    record, _ = await write_artifact_document(
        session_factory=env.factory,
        artifact_store=env.store,
        actor=ContentActor(owner, None, None, None, human=True),
        content=data,
        filename="notes.cognispkg",
        mime_type="application/zip",
        kind="file",
        purpose="user_artifact",
        supersedes=supersedes,
    )
    return str(record.artifact_id)


async def publish(
    env: PackageEnv,
    tmp_path: Path,
    version: str,
    *,
    visibility: str = "everyone",
    targets: list[str] | None = None,
    hosts: list[str] | None = None,
    **package: Any,
) -> None:
    data = notes_release(tmp_path, version, hosts=hosts, **package)
    await publish_personal(env, data, visibility=visibility, targets=targets or [])


async def publish_personal(
    env: PackageEnv,
    data: bytes,
    *,
    owner: str = PUBLISHER,
    visibility: str = "everyone",
    targets: list[str] | tuple[str, ...] = (),
) -> None:
    """Publish a version of one of ``owner``'s personal apps as Cognis does.

    The first version's archive becomes the app's source; later versions are made from
    that source, as package_release makes them (its publish step, without moving anyone's
    audience or planning setups): package_publish refuses an archive from elsewhere.
    """
    from cognis.core.packages.files import ZipPackageFiles

    package_id = json.loads(ZipPackageFiles(data).read_text("cognis-package.json"))["id"]
    async with env.factory() as db:
        own = sorted(
            await db.scalars(
                sa.select(PackageVersionRow).where(
                    PackageVersionRow.package_id == package_id,
                    PackageVersionRow.published_by == owner,
                )
            ),
            key=lambda row: releases.version_key(row.version),
            reverse=True,
        )
        head = await releases.source_head(db, owner, own)
    if head is None:
        result = await releases.publish(
            env.factory, env.store, owner, await upload(env, data, owner), visibility, list(targets)
        )
        assert result.published, result.report.errors
        return
    await releases.publish_source(
        env.factory,
        env.store,
        owner,
        data,
        base=releases.ReleaseBase(own[0].version, own[0].release_digest),
        previous=head.artifact_id,
        visibility=visibility,
        targets=list(targets),
    )


def lifecycle(env: PackageEnv) -> PackageLifecycle:
    return PackageLifecycle(env.factory, env.store)


def service(env: PackageEnv) -> PackageService:
    return PackageService(
        PackageRuntime(
            env.factory, env.store, env.official_store, controller_owner_id="controller:t"
        )
    )


async def get(env: PackageEnv, version: str, who: str = OWNER) -> PackageAudienceRow:
    return await lifecycle(env).install(who, PACKAGE_ID, version, "user")


async def configure(env: PackageEnv, owner: str = OWNER, **extra: Any) -> Any:
    return await service(env).create_plan(
        owner,
        PackagePlanRequest.model_validate(
            {
                "package_id": PACKAGE_ID,
                "action": "configure",
                "config": {"agent_id": ATLAS},
                **extra,
            }
        ),
    )


async def apply(env: PackageEnv, plan: Any, owner: str = OWNER) -> Any:
    return await service(env).apply_plan(owner, plan.plan_id, plan.plan_hash)


async def readable(
    env: PackageEnv, reader: str, *, task_id: str | None = None, project_id: str | None = None
) -> dict[str, str]:
    """Readable package skills and the skill version each resolves to."""
    async with env.factory() as db:
        rows, _, pins = await list_readable_skills_in_work_project(
            db,
            actor_email=reader,
            access_context=RuntimeAccessContext(user_email=reader, task_id=task_id),
            project_id=project_id,
        )
    return {row.skill_id: pins[row.skill_id] for row in rows if row.package_id is not None}


async def release_skill_version(env: PackageEnv, version: str) -> str:
    async with env.factory() as db:
        from cognis.store.models import PackageReleaseSkillRow

        row = await db.get(PackageReleaseSkillRow, (PACKAGE_ID, version, "notes"))
    assert row is not None
    return row.skill_version_id


async def instructions(env: PackageEnv, version_id: str) -> str:
    async with env.factory() as db:
        row = await db.get(SkillVersionRow, version_id)
    assert row is not None
    return str(row.instructions)


async def active_shares(env: PackageEnv) -> set[tuple[str, str | None]]:
    async with env.factory() as db:
        rows = await db.scalars(
            sa.select(SkillShareRow).where(
                SkillShareRow.skill_id == SKILL_ID, SkillShareRow.revoked_at.is_(None)
            )
        )
        return {(row.audience_type, row.audience_id) for row in rows}


async def error(call: Any) -> tuple[int, str]:
    with pytest.raises(PackageError) as caught:
        await call
    return caught.value.status, caught.value.code


@BACKENDS
async def test_round_trip_publish_get_configure_update_remove(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0")
        async with env.factory() as db:
            row = await db.get(PackageVersionRow, (PACKAGE_ID, "1.0.0"))
            assert row is not None
            assert (row.source, row.published_by, row.executable) == ("instance", OWNER, False)
            assert row.storage_ref is not None and row.storage_ref.startswith("rel_")
            skill = await db.get(SkillRow, SKILL_ID)
        assert skill is None  # skills appear only once someone installs

        await get(env, "1.0.0")
        async with env.factory() as db:
            skill = await db.get(SkillRow, SKILL_ID)
        assert skill is not None
        assert (skill.owner_email, skill.source, skill.package_id, skill.auto_load) == (
            None,
            "package",
            PACKAGE_ID,
            False,
        )
        v1 = await release_skill_version(env, "1.0.0")
        assert await readable(env, OWNER) == {SKILL_ID: v1}
        assert await readable(env, OTHER) == {}

        plan = await configure(env)
        assert plan.package_version == "1.0.0"
        result = await apply(env, plan)
        assert result.status == "applied"
        async with env.factory() as db:
            configuration = await db.get(PackageConfigurationRow, result.configuration_id)
        assert configuration is not None and configuration.package_version == "1.0.0"

        # 1.1.0 declares nothing new: the got record moves at once.
        await publish(env, tmp_path, "1.1.0")
        (change,) = await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        assert (change.outcome, change.version, change.pending_version) == (
            "updated",
            "1.1.0",
            None,
        )
        v2 = await release_skill_version(env, "1.1.0")
        assert await instructions(env, v2) == "Take a note (1.1.0)."
        assert await readable(env, OWNER) == {SKILL_ID: v2}

        removal = await service(env).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=PACKAGE_ID,
                action="remove",
                configuration_id=result.configuration_id,
            ),
        )
        assert removal.package_version == "1.0.0"
        assert (await apply(env, removal)).status == "applied"
        await lifecycle(env).remove(OWNER, PACKAGE_ID, "user")
        assert await readable(env, OWNER) == {}
        assert await active_shares(env) == set()


@BACKENDS
async def test_grown_capabilities_wait_for_accept_with_consent(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0")
        await get(env, "1.0.0")
        v1 = await release_skill_version(env, "1.0.0")
        await publish(env, tmp_path, "1.1.0", hosts=["api.example.org"])

        (change,) = await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        assert (change.outcome, change.version, change.pending_version) == (
            "pending",
            "1.0.0",
            "1.1.0",
        )
        assert await readable(env, OWNER) == {SKILL_ID: v1}

        assert await error(
            lifecycle(env).accept(
                OWNER, PACKAGE_ID, "1.1.0", agent_id=ATLAS, creation_origin=AGENT_COMPOSED
            )
        ) == (403, "consent_required")
        assert await error(lifecycle(env).accept(OWNER, PACKAGE_ID, "1.2.0")) == (
            409,
            "pending_changed",
        )

        # The owner's agent in a turn that acts for the owner may accept.
        accepted = await lifecycle(env).accept(
            OWNER, PACKAGE_ID, "1.1.0", agent_id=ATLAS, creation_origin=OWNER_DELEGATED
        )
        assert (accepted.version, accepted.pending_version) == ("1.1.0", None)
        assert await readable(env, OWNER) == {SKILL_ID: await release_skill_version(env, "1.1.0")}


@BACKENDS
async def test_a_tool_area_added_by_a_workflow_tool_call_waits_for_the_ok(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        hosts = ["api.example.org"]
        await publish(env, tmp_path, "1.0.0", hosts=hosts)
        await get(env, "1.0.0")
        # Both releases are executable; only 1.1.0 calls web_fetch from a workflow step.
        await publish(env, tmp_path, "1.1.0", hosts=hosts, tool_step=True)
        (change,) = await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        assert (change.outcome, change.version, change.pending_version) == (
            "pending",
            "1.0.0",
            "1.1.0",
        )


@BACKENDS
async def test_a_new_program_tool_waits_but_changed_code_does_not(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        hosts = ["api.example.org"]
        await publish(env, tmp_path, "1.0.0", hosts=hosts)
        await get(env, "1.0.0")
        # Same tool, host and areas; only the program's code differs.
        await publish(env, tmp_path, "1.1.0", hosts=hosts)
        (change,) = await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        assert (change.outcome, change.version, change.pending_version) == (
            "updated",
            "1.1.0",
            None,
        )
        # One more program tool with the same host is new capability code.
        await publish(env, tmp_path, "1.2.0", hosts=hosts, tools=("notes_record", "notes_purge"))
        (change,) = await lifecycle(env).update(OWNER, PACKAGE_ID, "1.2.0")
        assert (change.outcome, change.version, change.pending_version) == (
            "pending",
            "1.1.0",
            "1.2.0",
        )


@BACKENDS
async def test_another_tool_in_a_granted_area_does_not_wait_but_a_new_area_does(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        hosts = ["api.example.org"]
        await publish(env, tmp_path, "1.0.0", hosts=hosts, uses=("builtin:artifact_write",))
        await get(env, "1.0.0")
        # artifact_publish is in the same area, "Documents and files".
        await publish(env, tmp_path, "1.1.0", hosts=hosts, uses=("builtin:artifact_publish",))
        (change,) = await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        assert (change.outcome, change.version, change.pending_version) == (
            "updated",
            "1.1.0",
            None,
        )
        # manage_schedules brings in "Schedules", an area not granted yet.
        await publish(
            env,
            tmp_path,
            "1.2.0",
            hosts=hosts,
            uses=("builtin:artifact_publish", "builtin:manage_schedules"),
        )
        (change,) = await lifecycle(env).update(OWNER, PACKAGE_ID, "1.2.0")
        assert (change.outcome, change.version, change.pending_version) == (
            "pending",
            "1.1.0",
            "1.2.0",
        )


@BACKENDS
async def test_configured_work_stays_on_its_pinned_release_until_its_plan_applies(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0")
        await get(env, "1.0.0")
        result = await apply(env, await configure(env))
        async with env.factory() as db:
            schedule_id = await db.scalar(
                sa.select(PackageLedgerRow.resource_id).where(
                    PackageLedgerRow.configuration_id == result.configuration_id,
                    PackageLedgerRow.kind == "schedule",
                )
            )
            task = await create_task(
                db,
                created_by=OWNER,
                agent_id=ATLAS,
                title="Notes",
                source_type="scheduler",
                source_ref=schedule_id,
                status="completed",
            )
            await db.commit()
        await publish(env, tmp_path, "1.1.0")
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        v1 = await release_skill_version(env, "1.0.0")
        v2 = await release_skill_version(env, "1.1.0")

        assert await readable(env, OWNER) == {SKILL_ID: v2}
        assert await readable(env, OWNER, task_id=task.task_id) == {SKILL_ID: v1}

        upgrade = await configure(env, configuration_id=result.configuration_id)
        assert upgrade.package_version == "1.1.0"
        assert await readable(env, OWNER, task_id=task.task_id) == {SKILL_ID: v1}
        assert (await apply(env, upgrade)).status == "applied"
        assert await readable(env, OWNER, task_id=task.task_id) == {SKILL_ID: v2}


@BACKENDS
@pytest.mark.parametrize("race", ["update", "remove", "withdraw"])
async def test_an_old_review_is_stale_after_update_remove_or_withdraw(
    tmp_path: Path, backend: str, race: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0")
        await get(env, "1.0.0")
        reviewed = await configure(env)
        if race == "update":
            await publish(env, tmp_path, "1.1.0")
            await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        elif race == "remove":
            await lifecycle(env).remove(OWNER, PACKAGE_ID, "user")
        else:
            # A pending plan keeps a release in use; once it expires, withdraw goes through.
            assert await error(releases.withdraw(env.factory, OWNER, PACKAGE_ID, "1.0.0")) == (
                409,
                "version_in_use",
            )
            await lifecycle(env).remove(OWNER, PACKAGE_ID, "user")
            async with env.factory() as db:
                await db.execute(
                    sa.update(PackagePlanRow)
                    .where(PackagePlanRow.plan_id == reviewed.plan_id)
                    .values(expires_at=datetime(2026, 1, 1, tzinfo=UTC))
                )
                await db.commit()
            await releases.withdraw(env.factory, OWNER, PACKAGE_ID, "1.0.0")
            async with env.factory() as db:
                await db.execute(
                    sa.update(PackagePlanRow)
                    .where(PackagePlanRow.plan_id == reviewed.plan_id)
                    .values(expires_at=datetime(2099, 1, 1, tzinfo=UTC))
                )
                await db.commit()

        assert await error(apply(env, reviewed)) == (409, "plan_stale")
        async with env.factory() as db:
            assert (
                await db.scalar(sa.select(sa.func.count(PackageConfigurationRow.configuration_id)))
                == 0
            )
            assert await db.scalar(sa.select(sa.func.count(Schedule.schedule_id))) == 0


@BACKENDS
async def test_purged_upload_then_cold_cache_install(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        data = notes_release(tmp_path, "1.0.0")
        artifact_id = await upload(env, data)
        assert (
            await releases.publish(env.factory, env.store, PUBLISHER, artifact_id, "everyone", [])
        ).published
        async with env.factory() as db:
            record = await db.get(ArtifactRecordRow, artifact_id)
            assert record is not None
            await env.store.async_delete(record.namespace, record.object_id, record.filename)
            await db.delete(record)
            await db.commit()
        releases._cache.clear()

        await get(env, "1.0.0")
        assert await instructions(env, await release_skill_version(env, "1.0.0")) == (
            "Take a note (1.0.0)."
        )

        # Every cold read is verified against the digest.
        async with env.factory() as db:
            row = await db.get(PackageVersionRow, (PACKAGE_ID, "1.0.0"))
        assert row is not None and row.storage_ref is not None
        env.store.save(
            releases.RELEASE_NAMESPACE,
            row.storage_ref,
            releases.release_filename(PACKAGE_ID, "1.0.0"),
            data + b"tampered",
            "application/zip",
            None,
        )
        releases._cache.clear()
        assert await error(releases.load_release(env.factory, env.store, PACKAGE_ID, "1.0.0")) == (
            500,
            "release_corrupt",
        )


@BACKENDS
async def test_skill_id_rules(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        async with env.factory() as db:
            with pytest.raises(ValueError, match="reserved for app skills"):
                await create_skill(
                    db,
                    skill_id="pkg.local.alice.notes.notes",
                    name="x",
                    instructions="x",
                    owner_email=OWNER,
                )
            with pytest.raises(ValueError, match="reserved for app skills"):
                await create_skill(
                    db, skill_id="PKG.other", name="x", instructions="x", owner_email=OWNER
                )
            await db.rollback()
        await publish(env, tmp_path, "1.0.0")
        await get(env, "1.0.0")
        async with env.factory() as db:
            assert set(
                await db.scalars(
                    sa.select(SkillRow.skill_id).where(SkillRow.package_id == PACKAGE_ID)
                )
            ) == {"pkg.local.alice.notes.notes"}


@BACKENDS
async def test_direct_share_of_a_package_skill_is_refused(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0")
        await get(env, "1.0.0")
        async with env.factory() as db:
            with pytest.raises(SkillSharingError) as caught:
                await add_skill_share(db, SKILL_ID, "user", OTHER, OWNER)
        assert (caught.value.status, caught.value.code) == (409, "package_skill")
        assert await active_shares(env) == {("user", OWNER)}


TEAM = "proj_team"


async def seed_team(env: PackageEnv, *, agents: bool = True) -> str:
    """Team: Bob owns and manages it, Alice is a member, Carol a viewer; Atlas works in it."""
    async with env.factory() as db:
        await create_project(db, owner_email=OTHER, name="Team", project_id=TEAM)
        for email, permission in ((OWNER, "member"), (VIEWER, "viewer")):
            await create_project_grant(
                db,
                project_id=TEAM,
                granted_by=OTHER,
                grantee_user_email=email,
                permission=permission,
            )
        if agents:
            db.add(ProjectAgentRow(project_id=TEAM, agent_id=ATLAS, added_by=OWNER))
        await db.commit()
    return TEAM


@BACKENDS
async def test_project_deletion_removes_the_project_audience(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        project_id = await seed_team(env)
        await publish(env, tmp_path, "1.0.0")
        await lifecycle(env).install(OTHER, PACKAGE_ID, "1.0.0", "project", project_id)
        assert await active_shares(env) == {("project", project_id)}
        assert set(await readable(env, OWNER, project_id=project_id)) == {SKILL_ID}
        assert await readable(env, OWNER) == {}

        async with env.factory() as db:
            await update_project(db, project_id, status="deleted")
            await db.commit()
            audience = await db.scalar(sa.select(PackageAudienceRow))
        assert audience is not None and audience.removed_at is not None
        assert await active_shares(env) == set()
        assert await readable(env, OWNER, project_id=project_id) == {}


@BACKENDS
async def test_a_project_deletion_that_fails_late_changes_nothing(
    tmp_path: Path, backend: str
) -> None:
    import cognis.core.packages.audiences as audiences
    import cognis.store.queries as queries

    async with package_env(tmp_path, backend) as env:
        project_id = await seed_team(env)
        await publish(env, tmp_path, "1.0.0")
        await lifecycle(env).install(OTHER, PACKAGE_ID, "1.0.0", "project", project_id)

        end = audiences.end_audiences
        ended: list[bool] = []
        now = queries._utcnow

        async def end_then_mark(*args: Any, **kwargs: Any) -> None:
            await end(*args, **kwargs)
            ended.append(True)

        def failing_after_the_audiences_ended() -> datetime:
            if ended:
                raise RuntimeError("the database went away")
            return now()

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(audiences, "end_audiences", end_then_mark)
            patch.setattr(queries, "_utcnow", failing_after_the_audiences_ended)
            async with env.factory() as db:
                with pytest.raises(RuntimeError):
                    await update_project(db, project_id, status="deleted")
                await db.rollback()
        assert ended
        async with env.factory() as db:
            project = await db.get(ProjectRow, project_id)
            audience = await db.scalar(sa.select(PackageAudienceRow))
        assert project is not None and project.status == "active"
        assert audience is not None and audience.removed_at is None
        assert await active_shares(env) == {("project", project_id)}


async def test_two_releases_listing_skills_in_other_orders_install_concurrently(
    tmp_path: Path,
) -> None:
    # PostgreSQL only: it is where row locks can deadlock.
    import cognis.core.packages.audiences as audiences

    async with package_env(tmp_path, "postgres") as env:
        await publish(env, tmp_path, "1.0.0", skills=("alpha", "notes"))
        await publish(env, tmp_path, "1.1.0", skills=("notes", "alpha"))
        create = audiences._create_release_skill
        first_done: list[str] = []
        both_started = asyncio.Event()

        async def interleaved(
            db: Any, store: Any, package_id: str, version: str, *rest: Any
        ) -> None:
            await create(db, store, package_id, version, *rest)
            if version not in first_done:
                # Hold the first skill's locks until the other creator has its first too
                # (or, if it is blocked behind ours, for a moment).
                first_done.append(version)
                if len(first_done) == 2:
                    both_started.set()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(both_started.wait(), 3)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(audiences, "_create_release_skill", interleaved)
            await asyncio.gather(
                *(
                    audiences.ensure_release_skills(env.factory, env.store, PACKAGE_ID, version)
                    for version in ("1.0.0", "1.1.0")
                )
            )
        async with env.factory() as db:
            from cognis.store.models import PackageReleaseSkillRow

            rows = {
                (row.version, row.local_id)
                for row in await db.scalars(sa.select(PackageReleaseSkillRow))
            }
        assert rows == {
            ("1.0.0", "alpha"),
            ("1.0.0", "notes"),
            ("1.1.0", "alpha"),
            ("1.1.0", "notes"),
        }


async def test_project_deletion_ends_an_audience_installed_while_it_ran(tmp_path: Path) -> None:
    # PostgreSQL only: SQLite serializes the two writers, so the window does not exist.
    import cognis.core.packages.audiences as audiences

    other_package = "local.alice.memo"
    async with package_env(tmp_path, "postgres") as env:
        project_id = await seed_team(env)
        await publish(env, tmp_path, "1.0.0")
        await publish(env, tmp_path, "1.0.0", package_id=other_package)
        await lifecycle(env).install(OTHER, PACKAGE_ID, "1.0.0", "project", project_id)

        end = audiences.end_audiences
        raced: list[str] = []

        async def an_install_commits_first(db: Any, found: Any, **kwargs: Any) -> None:
            # After deletion enumerated the project's audiences, before its project lock.
            if not raced:
                row = await lifecycle(env).install(
                    OTHER, other_package, "1.0.0", "project", project_id
                )
                raced.append(row.audience_id)
            await end(db, found, **kwargs)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(audiences, "end_audiences", an_install_commits_first)
            async with env.factory() as db:
                await update_project(db, project_id, status="deleted")
                await db.commit()
        assert raced
        async with env.factory() as db:
            live = list(
                await db.scalars(
                    sa.select(PackageAudienceRow.package_id).where(
                        PackageAudienceRow.removed_at.is_(None)
                    )
                )
            )
        assert live == []


@BACKENDS
async def test_project_deletion_waits_for_an_applying_setup(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        project_id = await seed_team(env)
        await publish(env, tmp_path, "1.0.0")
        await lifecycle(env).install(OTHER, PACKAGE_ID, "1.0.0", "project", project_id)
        # Alice has no got record: the project audience is what covers her setup.
        plan = await configure(env, project_id=project_id)
        async with env.factory() as db:
            await db.execute(
                sa.update(PackagePlanRow)
                .where(PackagePlanRow.plan_id == plan.plan_id)
                .values(status="applying")
            )
            await db.commit()

        async with env.factory() as db:
            assert await error(update_project(db, project_id, status="deleted")) == (
                409,
                "in_use",
            )
            await db.rollback()
        async with env.factory() as db:
            project = await db.get(ProjectRow, project_id)
            assert project is not None and project.status == "active"
            audience = await db.scalar(sa.select(PackageAudienceRow))
            assert audience is not None and audience.removed_at is None
        assert await active_shares(env) == {("project", project_id)}

        async with env.factory() as db:
            await db.execute(
                sa.update(PackagePlanRow)
                .where(PackagePlanRow.plan_id == plan.plan_id)
                .values(status="failed")
            )
            await db.commit()
        async with env.factory() as db:
            await update_project(db, project_id, status="deleted")
            await db.commit()
        assert await active_shares(env) == set()


@BACKENDS
async def test_user_deletion_ends_got_records_and_setups(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id, _ = await _scheduled_setup(env, tmp_path)
        assert await active_shares(env) == {("user", OWNER)}
        plan = await service(env).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=PACKAGE_ID, action="remove", configuration_id=configuration_id
            ),
        )
        async with env.factory() as db:
            await db.execute(sa.update(User).where(User.email == OWNER).values(is_active=False))
            await db.execute(
                sa.update(PackagePlanRow)
                .where(PackagePlanRow.plan_id == plan.plan_id)
                .values(status="applying")
            )
            await db.commit()

        async def delete() -> dict[str, int]:
            async with env.factory() as db:
                try:
                    return await delete_user_data(
                        db, OWNER, actor_email=OTHER, artifact_store=env.store
                    )
                finally:
                    await db.commit()

        with pytest.raises(UserDeletionError) as refused:
            await delete()
        assert (refused.value.status, refused.value.code) == (409, "user_data_shared")
        assert refused.value.details == {"blocking": {"applying_package_plans": 1}}
        assert await active_shares(env) == {("user", OWNER)}

        async with env.factory() as db:
            await db.execute(
                sa.update(PackagePlanRow)
                .where(PackagePlanRow.plan_id == plan.plan_id)
                .values(status="failed")
            )
            await db.commit()
        await delete()
        assert await active_shares(env) == set()
        async with env.factory() as db:
            assert await db.scalar(sa.select(sa.func.count(PackageAudienceRow.audience_id))) == 0
            assert (
                await db.scalar(sa.select(sa.func.count(PackageConfigurationRow.configuration_id)))
                == 0
            )
            # The release stays for others; its skill rows have no owner to delete.
            assert await db.get(PackageVersionRow, (PACKAGE_ID, "1.0.0")) is not None


@BACKENDS
async def test_executable_and_project_audience_matrix(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        project_id = await seed_team(env)
        await publish(env, tmp_path, "1.0.0", hosts=["api.example.org"])
        async with env.factory() as db:
            row = await db.get(PackageVersionRow, (PACKAGE_ID, "1.0.0"))
        assert row is not None and row.executable

        # An executable release installed for a project projects nothing ...
        await lifecycle(env).install(OTHER, PACKAGE_ID, "1.0.0", "project", project_id)
        assert await active_shares(env) == set()
        assert await readable(env, OWNER, project_id=project_id) == {}
        # ... and does not cover a member's configuration.
        assert await error(configure(env, project_id=project_id)) == (
            403,
            "package_not_installed",
        )

        # Get needs the owner's consent; an agent-composed turn has none.
        assert await error(
            lifecycle(env).install(
                OWNER, PACKAGE_ID, "1.0.0", "user", agent_id=ATLAS, creation_origin=AGENT_COMPOSED
            )
        ) == (403, "consent_required")
        assert await active_shares(env) == set()
        await lifecycle(env).install(
            OWNER, PACKAGE_ID, "1.0.0", "user", agent_id=ATLAS, creation_origin=OWNER_DELEGATED
        )
        assert await active_shares(env) == {("user", OWNER)}
        assert set(await readable(env, OWNER)) == {SKILL_ID}
        assert await readable(env, OTHER, project_id=project_id) == {}
        # The got record now covers Alice's project setup.
        assert (await configure(env, project_id=project_id)).package_version == "1.0.0"

        # People get apps only for themselves; a member cannot install for the
        # project, nor anyone but an admin for the instance.
        assert await error(lifecycle(env).install(OWNER, PACKAGE_ID, "1.0.0", "user", OTHER)) == (
            403,
            "forbidden",
        )
        assert await error(
            lifecycle(env).install(OWNER, PACKAGE_ID, "1.0.0", "project", project_id)
        ) == (403, "forbidden")
        assert await error(lifecycle(env).install(VIEWER, PACKAGE_ID, "1.0.0", "instance")) == (
            403,
            "forbidden",
        )


@BACKENDS
async def test_non_executable_project_audience_covers_members(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        project_id = await seed_team(env)
        await publish(env, tmp_path, "1.0.0")
        await lifecycle(env).install(OTHER, PACKAGE_ID, "1.0.0", "project", project_id)
        plan = await configure(env, project_id=project_id)
        assert plan.package_version == "1.0.0"
        result = await apply(env, plan)
        assert result.status == "applied"
        # The only covering audience cannot go while the setup uses it.
        assert await error(lifecycle(env).remove(OTHER, PACKAGE_ID, "project", project_id)) == (
            409,
            "in_use",
        )
        # With Alice's own got record as a second cover, it can.
        await get(env, "1.0.0")
        await lifecycle(env).remove(OTHER, PACKAGE_ID, "project", project_id)
        assert await active_shares(env) == {("user", OWNER)}


async def _scheduled_setup(env: PackageEnv, tmp_path: Path) -> tuple[str, str]:
    await publish(env, tmp_path, "1.0.0")
    await get(env, "1.0.0")
    result = await apply(env, await configure(env))
    async with env.factory() as db:
        schedule_id = await db.scalar(
            sa.select(PackageLedgerRow.resource_id).where(
                PackageLedgerRow.configuration_id == result.configuration_id,
                PackageLedgerRow.kind == "schedule",
            )
        )
    assert schedule_id is not None
    return str(result.configuration_id), str(schedule_id)


@BACKENDS
async def test_an_upgrade_waits_for_running_work_and_holds_new_fires(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.packages import service as service_module
    from cognis.store.package_fences import admit_package_fire

    monkeypatch.setattr(service_module, "TASK_DRAIN_POLL_SECONDS", 0.05)
    async with package_env(tmp_path, backend) as env:
        configuration_id, schedule_id = await _scheduled_setup(env, tmp_path)
        async with env.factory() as db:
            task = await create_task(
                db,
                created_by=OWNER,
                agent_id=ATLAS,
                title="Notes",
                source_type="scheduler",
                source_ref=schedule_id,
                status="running",
            )
            await db.commit()
        await publish(env, tmp_path, "1.1.0")
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        upgrade = await configure(env, configuration_id=configuration_id)
        applying = asyncio.create_task(apply(env, upgrade))

        async def held() -> bool:
            async with env.factory() as db:
                admitted = await admit_package_fire(db, schedule_id)
                await db.rollback()
            return not admitted

        for _ in range(200):
            if await held():
                break
            await asyncio.sleep(0.02)
        # While it waits, the setup's schedules start nothing new.
        assert await held() and not applying.done()
        async with env.factory() as db:
            await db.execute(
                sa.update(Task).where(Task.task_id == task.task_id).values(status="completed")
            )
            await db.commit()
        result = await asyncio.wait_for(applying, timeout=10)
        assert result.status == "applied"
        assert not await held()


@BACKENDS
async def test_upgrade_and_remove_refuse_while_tasks_run(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta

    from cognis.core.packages import service as service_module

    monkeypatch.setattr(service_module, "TASK_DRAIN_WAIT", timedelta(0))
    monkeypatch.setattr(service_module, "TASK_DRAIN_POLL_SECONDS", 0.01)
    async with package_env(tmp_path, backend) as env:
        configuration_id, schedule_id = await _scheduled_setup(env, tmp_path)
        async with env.factory() as db:
            task = await create_task(
                db,
                created_by=OWNER,
                agent_id=ATLAS,
                title="Notes",
                source_type="scheduler",
                source_ref=schedule_id,
                status="running",
            )
            await db.commit()
        await publish(env, tmp_path, "1.1.0")
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        upgrade = await configure(env, configuration_id=configuration_id)
        removal = await service(env).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=PACKAGE_ID, action="remove", configuration_id=configuration_id
            ),
        )
        assert await error(apply(env, upgrade)) == (409, "tasks_running")
        assert await error(apply(env, removal)) == (409, "tasks_running")

        async with env.factory() as db:
            await db.execute(
                sa.update(Task).where(Task.task_id == task.task_id).values(status="completed")
            )
            await db.commit()
        assert (await apply(env, removal)).status == "applied"


@BACKENDS
async def test_a_claimed_fire_holds_an_upgrade_only_while_its_controller_holds_the_schedule(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta

    from cognis.core.packages import service as service_module
    from cognis.store.models import CoordinationLeaseRow

    monkeypatch.setattr(service_module, "TASK_DRAIN_WAIT", timedelta(0))
    monkeypatch.setattr(service_module, "TASK_DRAIN_POLL_SECONDS", 0.01)
    async with package_env(tmp_path, backend) as env:
        configuration_id, schedule_id = await _scheduled_setup(env, tmp_path)
        now = datetime.now(UTC)
        async with env.factory() as db:
            db.add(
                ScheduleFireRow(
                    fire_id="fire_live",
                    schedule_id=schedule_id,
                    fire_kind="recurring",
                    scheduled_fire_at=now - timedelta(minutes=1),
                    status="claimed",
                    attempt_count=0,
                )
            )
            db.add(
                CoordinationLeaseRow(
                    resource_key=f"schedule:{schedule_id}",
                    owner_id="controller:a",
                    fencing_token=1,
                    lease_expires_at=now + timedelta(minutes=5),
                )
            )
            await db.commit()
        await publish(env, tmp_path, "1.1.0")
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        upgrade = await configure(env, configuration_id=configuration_id)

        assert await error(apply(env, upgrade)) == (409, "tasks_running")

        # The controller stopped: its lease ran out and the fire stays claimed.
        async with env.factory() as db:
            await db.execute(
                sa.update(CoordinationLeaseRow)
                .where(CoordinationLeaseRow.resource_key == f"schedule:{schedule_id}")
                .values(lease_expires_at=now - timedelta(minutes=1))
            )
            await db.commit()
        retry = await configure(env, configuration_id=configuration_id)
        assert (await apply(env, retry)).status == "applied"


@BACKENDS
async def test_a_fire_defers_while_its_configuration_applies(tmp_path: Path, backend: str) -> None:
    from cognis.core.events import EventBus
    from cognis.core.scheduler import Scheduler
    from cognis.models.task import WorkOrigin
    from tests.unit.test_schedule_precheck import _SeedingTaskQueue

    async with package_env(tmp_path, backend) as env:
        configuration_id, schedule_id = await _scheduled_setup(env, tmp_path)
        async with env.factory() as db:
            await db.execute(
                sa.update(Schedule)
                .where(Schedule.schedule_id == schedule_id)
                .values(next_fire_at=datetime(2026, 1, 1, tzinfo=UTC))
            )
            await db.execute(
                sa.update(PackageConfigurationRow)
                .where(PackageConfigurationRow.configuration_id == configuration_id)
                .values(claim_plan_id="pplan_applying")
            )
            await db.commit()

        queue = _SeedingTaskQueue(env.factory)
        scheduler = Scheduler(
            env.factory,
            queue,
            EventBus(),
            controller_owner_id="controller:t",
        )
        assert await scheduler._fire_schedule(schedule_id) is None
        async with env.factory() as db:
            assert list(await db.scalars(sa.select(ScheduleFireRow))) == []
            schedule = await db.get(Schedule, schedule_id)
        assert schedule is not None
        assert schedule.next_fire_at.replace(tzinfo=UTC) == datetime(2026, 1, 1, tzinfo=UTC)

        async with env.factory() as db:
            await db.execute(
                sa.update(PackageConfigurationRow)
                .where(PackageConfigurationRow.configuration_id == configuration_id)
                .values(claim_plan_id=None)
            )
            await db.commit()
        assert await scheduler._fire_schedule(schedule_id) is not None
        async with env.factory() as db:
            assert len(list(await db.scalars(sa.select(ScheduleFireRow)))) == 1
        # The app's schedule runs the app's work.
        assert queue.submitted[-1]["origin"] == WorkOrigin(type="app", id=configuration_id)


@BACKENDS
async def test_a_recreated_schedule_defers_its_fires_while_its_apply_runs(
    tmp_path: Path, backend: str
) -> None:
    import cognis.core.schedule_management as schedule_management
    from cognis.store.package_fences import admit_package_fire

    async with package_env(tmp_path, backend) as env:
        configuration_id, old_schedule_id = await _scheduled_setup(env, tmp_path)
        # The owner deleted the app's schedule; the next setup plan recreates it.
        async with env.factory() as db:
            await db.execute(sa.delete(Schedule).where(Schedule.schedule_id == old_schedule_id))
            await db.commit()
        plan = await configure(env, configuration_id=configuration_id)
        assert [op.action for op in plan.operations if op.kind == "schedule"] == ["create"]

        admitted: dict[str, bool] = {}
        create = schedule_management.create_user_schedule

        async def create_then_fire(**kwargs: Any) -> Any:
            row = await create(**kwargs)
            async with env.factory() as db:
                admitted[row.schedule_id] = await admit_package_fire(db, row.schedule_id)
            return row

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(schedule_management, "create_user_schedule", create_then_fire)
            assert (await apply(env, plan)).status == "applied"
        ((new_schedule_id, fired),) = admitted.items()
        assert new_schedule_id != old_schedule_id
        assert fired is False


@BACKENDS
async def test_a_setup_does_not_keep_or_adopt_a_workflow_another_setup_manages(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        first, _ = await _scheduled_setup(env, tmp_path)
        second = (await apply(env, await configure(env))).configuration_id
        async with env.factory() as db:
            workflow_id = await db.scalar(
                sa.select(PackageLedgerRow.resource_id).where(
                    PackageLedgerRow.configuration_id == first,
                    PackageLedgerRow.kind == "workflow",
                )
            )
        assert workflow_id is not None

        # The first setup's next plan keeps its workflow as it is (noop) ...
        noop = await configure(env, configuration_id=first)
        assert [op.action for op in noop.operations if op.kind == "workflow"] == ["noop"]
        # ... and, once its ledger lost the row, cannot take it back: only its ledger
        # proves the app made it.
        async with env.factory() as db:
            await db.execute(
                sa.delete(PackageLedgerRow).where(
                    PackageLedgerRow.configuration_id == first,
                    PackageLedgerRow.kind == "workflow",
                )
            )
            await db.commit()
        assert await error(configure(env, configuration_id=first)) == (409, "resource_conflict")

        # Meanwhile the second setup came to manage that workflow; the plan made before
        # is refused before anything is read or written.
        async with env.factory() as db:
            await db.execute(
                sa.update(PackageLedgerRow)
                .where(
                    PackageLedgerRow.configuration_id == second,
                    PackageLedgerRow.kind == "workflow",
                )
                .values(resource_id=workflow_id)
            )
            await db.commit()
        assert await error(apply(env, noop)) == (422, "out_of_scope")
        async with env.factory() as db:
            holders = set(
                await db.scalars(
                    sa.select(PackageLedgerRow.configuration_id).where(
                        PackageLedgerRow.kind == "workflow",
                        PackageLedgerRow.resource_id == workflow_id,
                    )
                )
            )
        assert holders == {second}


@BACKENDS
async def test_withdraw_export_and_reaper(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", visibility="people", targets=[OTHER])
        assert await error(lifecycle(env).install(VIEWER, PACKAGE_ID, "1.0.0", "user")) == (
            404,
            "package_not_found",
        )
        exported, _version = await releases.export(
            env.factory, env.store, OTHER, PACKAGE_ID, "1.0.0"
        )
        async with env.factory() as db:
            record = await db.get(ArtifactRecordRow, exported)
        assert record is not None and record.owner_email == OTHER

        await lifecycle(env).install(OTHER, PACKAGE_ID, "1.0.0", "user")
        assert await error(releases.withdraw(env.factory, OWNER, PACKAGE_ID, "1.0.0")) == (
            409,
            "version_in_use",
        )
        version_id = await release_skill_version(env, "1.0.0")
        await lifecycle(env).remove(OTHER, PACKAGE_ID, "user")
        await releases.withdraw(env.factory, OWNER, PACKAGE_ID, "1.0.0")
        assert await error(lifecycle(env).install(OTHER, PACKAGE_ID, "1.0.0", "user")) == (
            404,
            "package_not_found",
        )
        # A withdrawn version is never published again.
        data = notes_release(tmp_path / "again", "1.0.0")
        assert await error(
            releases.publish(env.factory, env.store, OWNER, await upload(env, data), "everyone", [])
        ) == (409, "version_exists")

        assert await reap_withdrawn_release_payloads(env.factory, env.store) == 1
        async with env.factory() as db:
            row = await db.get(PackageVersionRow, (PACKAGE_ID, "1.0.0"))
            kept = await db.get(SkillVersionRow, version_id)
        assert row is not None and row.storage_ref is None and row.withdrawn_at is not None
        assert kept is not None
        assert await reap_withdrawn_release_payloads(env.factory, env.store) == 0


@BACKENDS
async def test_concurrent_publishes_of_one_version_leave_one_release(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        archives = [
            notes_release(tmp_path / name, "1.0.0", instructions=f"Take a note ({name}).")
            for name in ("first", "second")
        ]
        uploads = [await upload(env, data) for data in archives]
        # Both pass the early version check and store their archive before either
        # writes its row.
        saved = asyncio.Barrier(2)
        save = env.store.async_save
        objects: list[str] = []

        async def save_then_wait(*args: Any, **kwargs: Any) -> Any:
            result = await save(*args, **kwargs)
            if args[0] == releases.RELEASE_NAMESPACE:
                objects.append(args[1])
                await saved.wait()
            return result

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(env.store, "async_save", save_then_wait)
            outcomes = await asyncio.gather(
                *(
                    releases.publish(env.factory, env.store, OWNER, artifact_id, "everyone", [])
                    for artifact_id in uploads
                ),
                return_exceptions=True,
            )
        refused = [item for item in outcomes if isinstance(item, PackageError)]
        assert len(refused) == 1 and refused[0].code == "version_exists"
        async with env.factory() as db:
            rows = list(await db.scalars(sa.select(PackageVersionRow)))
        assert len(rows) == 1
        assert len(set(objects)) == 2 and rows[0].storage_ref in objects
        for object_id in objects:
            stored = await env.store.async_exists(
                releases.RELEASE_NAMESPACE,
                object_id,
                releases.release_filename(PACKAGE_ID, "1.0.0"),
            )
            assert stored == (object_id == rows[0].storage_ref)


@BACKENDS
async def test_a_failed_publish_of_the_same_bytes_leaves_the_winner_readable(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        data = notes_release(tmp_path, "1.0.0")
        uploads = [await upload(env, data) for _ in range(2)]
        # Both store the same bytes before either writes its row. The other's write
        # fails for another reason, and it cleans up before the first one commits.
        saved = asyncio.Barrier(2)
        save = env.store.async_save
        delete = env.store.async_delete
        record = releases._record_release
        writing = asyncio.Event()
        cleaned = asyncio.Event()

        async def save_then_wait(*args: Any, **kwargs: Any) -> Any:
            result = await save(*args, **kwargs)
            if args[0] == releases.RELEASE_NAMESPACE:
                await saved.wait()
            return result

        async def delete_then_signal(*args: Any, **kwargs: Any) -> Any:
            result = await delete(*args, **kwargs)
            if args[0] == releases.RELEASE_NAMESPACE:
                cleaned.set()
            return result

        async def one_write_fails(*args: Any, **kwargs: Any) -> None:
            if writing.is_set():
                raise OSError("database unavailable")
            writing.set()
            await cleaned.wait()
            await record(*args, **kwargs)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(env.store, "async_save", save_then_wait)
            patch.setattr(env.store, "async_delete", delete_then_signal)
            patch.setattr(releases, "_record_release", one_write_fails)
            # A publish that skips its cleanup would leave the winner waiting forever.
            outcomes = await asyncio.wait_for(
                asyncio.gather(
                    *(
                        releases.publish(env.factory, env.store, OWNER, artifact_id, "everyone", [])
                        for artifact_id in uploads
                    ),
                    return_exceptions=True,
                ),
                timeout=5,
            )
        assert sorted(type(item).__name__ for item in outcomes) == ["OSError", "PublishResult"]
        releases.forget_cached_release(hashlib.sha256(data).hexdigest())
        package, _row = await releases.load_release(env.factory, env.store, PACKAGE_ID, "1.0.0")
        assert package.manifest.version == "1.0.0"


@BACKENDS
async def test_a_first_publisher_publishes_two_apps_at_once(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        archives = {
            package_id: notes_release(tmp_path / package_id, "1.0.0", package_id=package_id)
            for package_id in (PACKAGE_ID, "local.alice.memo")
        }
        uploads = [await upload(env, data) for data in archives.values()]
        # Neither publisher row exists when both write theirs.
        saved = asyncio.Barrier(2)
        save = env.store.async_save

        async def save_then_wait(*args: Any, **kwargs: Any) -> Any:
            result = await save(*args, **kwargs)
            if args[0] == releases.RELEASE_NAMESPACE:
                await saved.wait()
            return result

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(env.store, "async_save", save_then_wait)
            outcomes = await asyncio.gather(
                *(
                    releases.publish(env.factory, env.store, OWNER, artifact_id, "everyone", [])
                    for artifact_id in uploads
                ),
                return_exceptions=True,
            )
        assert [getattr(item, "published", item) for item in outcomes] == [True, True]
        async with env.factory() as db:
            publishers = list(
                await db.execute(
                    sa.select(PackagePublisherRow.publisher_id, PackagePublisherRow.user_email)
                )
            )
        assert [tuple(row) for row in publishers] == [("local.alice", OWNER)]


async def test_a_publish_whose_row_write_fails_leaves_no_stored_archive(tmp_path: Path) -> None:
    async with package_env(tmp_path, "sqlite") as env:
        data = notes_release(tmp_path, "1.0.0")
        artifact_id = await upload(env, data)

        async def broken(*args: Any, **kwargs: Any) -> None:
            raise OSError("database unavailable")

        save = env.store.async_save
        objects: list[str] = []

        async def recorded_save(*args: Any, **kwargs: Any) -> Any:
            if args[0] == releases.RELEASE_NAMESPACE:
                objects.append(args[1])
            return await save(*args, **kwargs)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(env.store, "async_save", recorded_save)
            patch.setattr(releases, "_record_release", broken)
            with pytest.raises(OSError):
                await releases.publish(env.factory, env.store, OWNER, artifact_id, "everyone", [])
        (object_id,) = objects
        assert not await env.store.async_exists(
            releases.RELEASE_NAMESPACE, object_id, releases.release_filename(PACKAGE_ID, "1.0.0")
        )


async def test_concurrent_gets_create_one_audience(tmp_path: Path) -> None:
    async with package_env(tmp_path, "sqlite") as env:
        await publish(env, tmp_path, "1.0.0")
        outcomes = await asyncio.gather(
            get(env, "1.0.0"), get(env, "1.0.0"), return_exceptions=True
        )
        assert sum(isinstance(item, PackageAudienceRow) for item in outcomes) == 1
        async with env.factory() as db:
            assert await db.scalar(sa.select(sa.func.count(PackageAudienceRow.audience_id))) == 1


@BACKENDS
async def test_each_setup_gets_its_own_workflow(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0")
        await get(env, "1.0.0")
        first = await apply(env, await configure(env))
        second = await apply(env, await configure(env, config={"agent_id": BROOK}))
        assert (first.status, second.status) == ("applied", "applied")
        workflows = {}
        async with env.factory() as db:
            for result in (first, second):
                workflows[result.configuration_id] = await db.scalar(
                    sa.select(PackageLedgerRow.resource_id).where(
                        PackageLedgerRow.configuration_id == result.configuration_id,
                        PackageLedgerRow.kind == "workflow",
                    )
                )
        assert workflows == {
            configuration_id: "pkg-"
            + hashlib.sha256((PACKAGE_ID + configuration_id).encode()).hexdigest()[:12]
            + "-workflow.notes"
            for configuration_id in (first.configuration_id, second.configuration_id)
        }


@BACKENDS
async def test_rendered_programs_need_an_executable_release(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", config_actions=True)
        async with env.factory() as db:
            row = await db.get(PackageVersionRow, (PACKAGE_ID, "1.0.0"))
        assert row is not None and not row.executable
        await get(env, "1.0.0")
        no_actions = await configure(env, config={"agent_id": ATLAS, "actions": {}})
        assert no_actions.package_version == "1.0.0"
        actions = {"record": {"label": "Record", "kind": "workflow", "workflow_id": "notes"}}
        assert await error(configure(env, config={"agent_id": ATLAS, "actions": actions})) == (
            422,
            "release_mismatch",
        )


@BACKENDS
async def test_a_release_not_flagged_for_its_workflow_program_is_refused(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", tool_step=True)
        async with env.factory() as db:
            row = await db.get(PackageVersionRow, (PACKAGE_ID, "1.0.0"))
            assert row is not None and row.executable is True
            # As if an older validator had recorded the release without the flag.
            row.executable = False
            await db.commit()
        await get(env, "1.0.0")
        assert await error(configure(env)) == (422, "release_mismatch")
        async with env.factory() as db:
            assert await db.scalar(sa.select(sa.func.count(PackagePlanRow.plan_id))) == 0


async def start_on_queue(env: PackageEnv, task_id: str, queue_name: str, run: Any) -> None:
    """Start ``task_id`` through the real task queue; ``run(task)`` stands in for its steps."""
    from types import SimpleNamespace

    from cognis.core.events import EventBus
    from cognis.core.task_queue import TaskQueue
    from cognis.core.workflow_registry import WorkflowRegistry
    from cognis.models.task import TaskStatus

    class Steps:
        async def execute_workflow(self, task: Any, workflow: Any, *, cancel_event: Any) -> Any:
            await run(task)
            return SimpleNamespace(status=TaskStatus.PAUSED, task_id=task.task_id)

    class Agents:
        async def get(self, agent_id: str, *, owner_email: str) -> Any:
            return SimpleNamespace(owner_email=OWNER)

    queue = TaskQueue(
        session_factory=env.factory,
        workflow_engine=Steps(),  # type: ignore[arg-type]
        workflow_registry=WorkflowRegistry(env.factory),
        event_bus=EventBus(),
        agent_registry=Agents(),
    )
    await queue._try_pick_and_run(queue_name=queue_name)
    await queue._active_runs[task_id]


def two_step_workflow() -> Any:
    from cognis.models.workflow import StepDefinition, Workflow

    return Workflow(
        workflow_id="wf:record",
        name="Record",
        steps=[
            StepDefinition(name="read", type="run", prompt="Read"),
            StepDefinition(name="write", type="run", prompt="Write"),
        ],
    )


async def queue_document_action(env: PackageEnv, configuration_id: str) -> str:
    """Queue an action run on the setup's Rich document, as the action endpoint does."""
    from cognis.models.workflow import WorkflowState
    from cognis.models.workflow import pin_effective_workflow as pin
    from cognis.store.models import DeliverableActionRun

    workflow = two_step_workflow()
    async with env.factory() as db:
        lineage_id = await db.scalar(
            sa.select(PackageLedgerRow.resource_id).where(
                PackageLedgerRow.configuration_id == configuration_id,
                PackageLedgerRow.kind == "rich_document",
            )
        )
        assert lineage_id is not None
        task = await create_task(
            db,
            created_by=OWNER,
            agent_id=ATLAS,
            title="Record",
            source_type="deliverable_action",
            source_ref="run_record",
            status="ready",
            queue_name="actions",
            workflow_id=workflow.workflow_id,
            workflow_state=pin(WorkflowState(), workflow).model_dump(mode="json"),
        )
        db.add(
            DeliverableActionRun(
                run_id="run_record",
                lineage_id=lineage_id,
                deliverable_id="dlv_any",
                action="record",
                triggered_by=f"user:{OWNER}",
                surface="web",
                inputs={},
                params={},
                status="queued",
                task_id=task.task_id,
            )
        )
        await db.commit()
    return task.task_id


async def upgrade_to_1_1(env: PackageEnv, configuration_id: str) -> None:
    await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
    upgrade = await configure(
        env, configuration_id=configuration_id, config={"agent_id": ATLAS, "actions": {}}
    )
    assert (await apply(env, upgrade)).status == "applied"


@BACKENDS
async def test_a_queued_document_action_starts_on_the_release_current_then(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", config_actions=True)
        await get(env, "1.0.0")
        result = await apply(env, await configure(env, config={"agent_id": ATLAS, "actions": {}}))
        assert result.status == "applied", result
        await publish(env, tmp_path, "1.1.0", config_actions=True)
        task_id = await queue_document_action(env, str(result.configuration_id))
        # The setup moves to 1.1.0 while the action still waits; apply does not wait.
        await upgrade_to_1_1(env, str(result.configuration_id))
        resolved: list[dict[str, str]] = []

        async def one_step(task: Any) -> None:
            resolved.append(await readable(env, OWNER, task_id=task.task_id))

        await start_on_queue(env, task_id, "actions", one_step)
        v2 = await release_skill_version(env, "1.1.0")
        assert v2 != await release_skill_version(env, "1.0.0")
        assert resolved == [{SKILL_ID: v2}]


@BACKENDS
async def test_a_running_document_action_keeps_the_release_it_started_on(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", config_actions=True)
        await get(env, "1.0.0")
        result = await apply(env, await configure(env, config={"agent_id": ATLAS, "actions": {}}))
        assert result.status == "applied", result
        await publish(env, tmp_path, "1.1.0", config_actions=True)
        v1 = await release_skill_version(env, "1.0.0")
        # Someone ran an action on the app's document; its task waits on the queue.
        task_id = await queue_document_action(env, str(result.configuration_id))
        resolved: dict[str, dict[str, str]] = {}

        async def two_steps(task: Any) -> None:
            # The setup moves to 1.1.0 between the action's two steps.
            resolved["read"] = await readable(env, OWNER, task_id=task.task_id)
            await upgrade_to_1_1(env, str(result.configuration_id))
            resolved["write"] = await readable(env, OWNER, task_id=task.task_id)

        await start_on_queue(env, task_id, "actions", two_steps)
        assert resolved == {"read": {SKILL_ID: v1}, "write": {SKILL_ID: v1}}
        # 1.1.0 changed the skill, and the setup now runs 1.1.0 for work it starts later.
        assert await release_skill_version(env, "1.1.0") != v1
        async with env.factory() as db:
            configuration = await db.get(PackageConfigurationRow, result.configuration_id)
        assert configuration is not None and configuration.package_version == "1.1.0"


@BACKENDS
async def test_a_scheduled_task_a_precheck_advanced_is_pinned_when_it_starts(
    tmp_path: Path, backend: str
) -> None:
    from cognis.models.workflow import WorkflowState
    from cognis.models.workflow import pin_effective_workflow as pin

    async with package_env(tmp_path, backend) as env:
        configuration_id, schedule_id = await _scheduled_setup(env, tmp_path)
        # The fire's precheck ran the first step before the task existed and hands its
        # progress to the task.
        state = pin(WorkflowState(), two_step_workflow())
        state.current_step_index = 1
        state.step_outputs["read"] = {"summary": "Two new notes.", "outputs": {}}
        async with env.factory() as db:
            task = await create_task(
                db,
                created_by=OWNER,
                agent_id=ATLAS,
                title="Notes",
                source_type="scheduler",
                source_ref=schedule_id,
                status="ready",
                workflow_id="wf:record",
                workflow_state=state.model_dump(mode="json"),
            )
            await db.commit()

        async def nothing(task: Any) -> None:
            return None

        await start_on_queue(env, task.task_id, "default", nothing)
        async with env.factory() as db:
            row = await db.get(Task, task.task_id)
        assert row is not None and row.workflow_state is not None
        assert row.workflow_state["package_release"] == {
            "configuration_id": configuration_id,
            "package_id": PACKAGE_ID,
            "version": "1.0.0",
        }


@BACKENDS
async def test_a_private_package_is_indistinguishable_from_an_unknown_one(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", visibility="people", targets=[OTHER])
        unknown = await error(
            service(env).create_plan(
                VIEWER,
                PackagePlanRequest.model_validate(
                    {"package_id": "local.alice.absent", "action": "configure", "config": {}}
                ),
            )
        )
        assert unknown == (404, "package_not_found")
        assert await error(configure(env, owner=VIEWER)) == unknown
        # Someone the release is visible to learns they need to get it first.
        assert await error(configure(env, owner=OTHER)) == (403, "package_not_installed")


@BACKENDS
async def test_configured_work_keeps_a_skill_its_release_has(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id, schedule_id = await _scheduled_setup(env, tmp_path)
        async with env.factory() as db:
            task = await create_task(
                db,
                created_by=OWNER,
                agent_id=ATLAS,
                title="Notes",
                source_type="scheduler",
                source_ref=schedule_id,
                status="running",
            )
            await db.commit()
        # 1.1.0 drops the skill: the got record moves and the share goes.
        await publish(env, tmp_path, "1.1.0", skill=False)
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        assert await active_shares(env) == set()
        assert await readable(env, OWNER) == {}
        # The setup still runs 1.0.0, which has it.
        assert await readable(env, OWNER, task_id=task.task_id) == {
            SKILL_ID: await release_skill_version(env, "1.0.0")
        }


@BACKENDS
async def test_project_membership_is_rechecked_when_the_plan_is_claimed(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        project_id = await seed_team(env)
        await publish(env, tmp_path, "1.0.0")
        await get(env, "1.0.0")
        plan = await configure(env, project_id=project_id)
        checked = PackageService._require_project_agents

        async def revoked_after_the_early_checks(
            self: Any, owner: str, plan: Any, project: str
        ) -> None:
            await checked(self, owner, plan, project)
            async with env.factory() as db:
                await db.execute(
                    sa.delete(ProjectGrantRow).where(
                        ProjectGrantRow.project_id == project,
                        ProjectGrantRow.grantee_user_email == owner,
                    )
                )
                await db.commit()

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(PackageService, "_require_project_agents", revoked_after_the_early_checks)
            assert await error(apply(env, plan)) == (409, "plan_stale")
        async with env.factory() as db:
            assert await db.scalar(sa.select(sa.func.count(Schedule.schedule_id))) == 0


@BACKENDS
async def test_a_former_member_cannot_apply_a_removal_in_the_project(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        project_id = await seed_team(env)
        await publish(env, tmp_path, "1.0.0")
        await get(env, "1.0.0")
        configured = await apply(env, await configure(env, project_id=project_id))
        removal = await service(env).create_plan(
            OWNER,
            PackagePlanRequest(
                package_id=PACKAGE_ID,
                action="remove",
                configuration_id=configured.configuration_id,
            ),
        )
        checked = PackageService._require_project_agents

        async def revoked_after_the_early_checks(
            self: Any, owner: str, plan: Any, project: str
        ) -> None:
            await checked(self, owner, plan, project)
            async with env.factory() as db:
                await db.execute(
                    sa.update(ProjectGrantRow)
                    .where(
                        ProjectGrantRow.project_id == project,
                        ProjectGrantRow.grantee_user_email == owner,
                    )
                    .values(revoked_at=datetime(2026, 12, 1, tzinfo=UTC))
                )
                await db.commit()

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(PackageService, "_require_project_agents", revoked_after_the_early_checks)
            assert await error(apply(env, removal)) == (409, "plan_stale")
        async with env.factory() as db:
            assert await db.scalar(sa.select(sa.func.count(Schedule.schedule_id))) == 1


def test_rest_skill_readers_serve_the_readers_release(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fastapi.testclient import TestClient

    from cognis.api.app import create_app
    from cognis.store.queries import create_user

    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as client:
        app: Any = client.app
        env = PackageEnv(
            None,  # type: ignore[arg-type]
            app.state.session_factory,
            app.state.artifact_store,
            None,  # type: ignore[arg-type]
            {},
            app.state.package_service.runtime.official_store,
        )

        async def seed() -> None:
            async with env.factory() as db:
                await create_user(db, OWNER, "Alice", "!")
                await create_user(db, OTHER, "Bob", "!")
                await db.commit()
            await publish(env, tmp_path, "1.0.0")
            await get(env, "1.0.0", who=OTHER)
            # Alice's own executable 1.1.0 moves the skill row's head.
            await publish(
                env,
                tmp_path,
                "1.1.0",
                visibility="people",
                targets=[OWNER],
                hosts=["api.example.org"],
            )
            await get(env, "1.1.0")

        client.portal.call(seed)
        token = app.state.auth_provider.sign_access_token(OTHER, "Bob", "user")
        bob = {"Authorization": f"Bearer {token}"}
        base = f"/api/v1/skills/{SKILL_ID}"

        detail = client.get(base, headers=bob)
        assert detail.status_code == 200
        assert detail.json()["instructions"] == "Take a note (1.0.0)."
        versions = client.get(f"{base}/versions", headers=bob)
        assert [item["instructions"] for item in versions.json()] == ["Take a note (1.0.0)."]
        exported = client.post(f"{base}/export", headers=bob, params={"format": "skill_md"})
        assert exported.status_code == 200
        assert "Take a note (1.0.0)." in exported.json()["content"]
        assert "1.1.0" not in exported.json()["content"]

        # The decomposition preview sends the model Bob's release, not the head.
        import cognis.core.workflow_composition as composition

        sent: list[str] = []

        async def model_boundary(**kwargs: Any) -> Any:
            sent.append(kwargs["instructions"])
            raise ValueError("no model in this test")

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(app.state.providers, "llm", object(), raising=False)
            patch.setattr(composition, "decompose_skill_material", model_boundary)
            preview = client.post(f"{base}/decompose-preview", headers=bob)
        assert preview.status_code == 502
        assert sent == ["Take a note (1.0.0)."]


def test_rest_readers_do_not_serve_a_skill_the_readers_release_dropped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fastapi.testclient import TestClient

    from cognis.api.app import create_app
    from cognis.store.queries import create_user

    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as client:
        app: Any = client.app
        env = PackageEnv(
            None,  # type: ignore[arg-type]
            app.state.session_factory,
            app.state.artifact_store,
            None,  # type: ignore[arg-type]
            {},
            app.state.package_service.runtime.official_store,
        )

        async def seed() -> None:
            async with env.factory() as db:
                for email, name in ((OWNER, "Alice"), (OTHER, "Bob"), (VIEWER, "Carol")):
                    await create_user(db, email, name, "!")
                await db.commit()
            await _team_on_v1_alice_on_v2(env, tmp_path)

        client.portal.call(seed)
        base = f"/api/v1/skills/{SKILL_ID}"
        params = {"project_id": TEAM}

        def reader(email: str, name: str) -> dict[str, str]:
            token = app.state.auth_provider.sign_access_token(email, name, "user")
            return {"Authorization": f"Bearer {token}"}

        carol = client.get(base, headers=reader(VIEWER, "Carol"), params=params)
        assert carol.status_code == 200
        assert carol.json()["instructions"] == "Take a note (1.0.0)."
        alice = reader(OWNER, "Alice")
        assert client.get(base, headers=alice, params=params).status_code == 404
        assert client.get(f"{base}/versions", headers=alice, params=params).status_code == 404
        listed = client.get("/api/v1/skills", headers=alice, params=params)
        assert listed.status_code == 200
        assert SKILL_ID not in {item["skill_id"] for item in listed.json()}


async def _team_on_v1_alice_on_v2(env: PackageEnv, tmp_path: Path) -> None:
    """The team audience is on 1.0.0 (with the skill), Alice's own record on 1.1.0 (without)."""
    await seed_team(env, agents=False)
    await publish(env, tmp_path, "1.0.0")
    await lifecycle(env).install(OTHER, PACKAGE_ID, "1.0.0", "project", TEAM)
    await publish(env, tmp_path, "1.1.0", skill=False)
    await get(env, "1.1.0")


@BACKENDS
async def test_a_skill_the_readers_release_dropped_is_not_resolved(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await _team_on_v1_alice_on_v2(env, tmp_path)
        assert await active_shares(env) == {("project", TEAM)}
        assert await readable(env, VIEWER, project_id=TEAM) == {
            SKILL_ID: await release_skill_version(env, "1.0.0")
        }
        assert await readable(env, OWNER, project_id=TEAM) == {}


# -- languages (E2) ----------------------------------------------------------------------

TWO_LANGUAGES = {
    "en": {"heading": "Notes", "footer": "Kept by Cognis"},
    "cs": {"heading": "Poznámky"},  # no footer: falls back to English
}


async def notes_document(env: PackageEnv, configuration_id: str) -> dict[str, Any]:
    async with env.factory() as db:
        lineage = await db.scalar(
            sa.select(PackageLedgerRow.resource_id).where(
                PackageLedgerRow.configuration_id == configuration_id,
                PackageLedgerRow.resource_key == "document.notes",
            )
        )
        assert lineage is not None
        head = await get_deliverable_lineage_head(db, lineage)
    assert head is not None
    await hydrate_deliverable_payload(head, env.store)
    sources = head.rich_payload.get("data_sources")
    return {
        "title": head.title,
        "blocks": head.rich_payload["blocks"],
        **({"data_sources": sources} if sources else {}),
    }


@BACKENDS
async def test_a_package_in_two_languages_offers_renders_and_switches_them(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", config_actions=True, languages=TWO_LANGUAGES)
        await get(env, "1.0.0")
        detail = await service(env).get_package(OWNER, PACKAGE_ID)
        assert detail.config_schema["properties"]["language"] == {
            "type": "string",
            "title": "Language",
            "description": "The language of the app's documents and the labels it adds to your data.",
            "enum": ["en", "cs"],
            "default": "en",
        }
        async with env.factory() as db:
            await upsert_user_ui_state(db, OWNER, "ui.preferences", {"display": {"language": "cs"}})
            await db.commit()
        detail = await service(env).get_package(OWNER, PACKAGE_ID)
        assert detail.config_schema["properties"]["language"]["default"] == "cs"

        created = await configure(env, config={"agent_id": ATLAS, "actions": {}})
        assert created.config["language"] == "cs"
        result = await apply(env, created)
        assert result.status == "applied", result.operation_results
        # The footer the Czech catalog lacks shows in English.
        assert await notes_document(env, result.configuration_id) == {
            "title": "Poznámky",
            "blocks": [{"type": "markdown", "content": "Poznámky / Kept by Cognis"}],
        }

        unchanged = await configure(
            env,
            config={"agent_id": ATLAS, "actions": {}},
            configuration_id=result.configuration_id,
        )
        assert {op.action for op in unchanged.operations} == {"noop"}
        switched = await configure(
            env,
            config={"agent_id": ATLAS, "actions": {}, "language": "en"},
            configuration_id=result.configuration_id,
        )
        (document,) = [op for op in switched.operations if op.resource_key == "document.notes"]
        assert document.action == "update"
        assert (await apply(env, switched)).status == "applied"
        assert (await notes_document(env, result.configuration_id))["title"] == "Notes"

        refused = await error(
            configure(env, config={"agent_id": ATLAS, "actions": {}, "language": "de"})
        )
        assert refused[0] == 422


@BACKENDS
async def test_a_setup_from_before_its_app_had_languages_keeps_its_language(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", config_actions=True)
        await get(env, "1.0.0")
        result = await apply(env, await configure(env, config={"agent_id": ATLAS, "actions": {}}))
        assert result.status == "applied", result.operation_results
        await publish(env, tmp_path, "1.1.0", config_actions=True, languages=TWO_LANGUAGES)
        await lifecycle(env).update(OWNER, PACKAGE_ID, "1.1.0")
        async with env.factory() as db:
            await upsert_user_ui_state(db, OWNER, "ui.preferences", {"display": {"language": "cs"}})
            await db.commit()

        settings = await service(env).get_configuration(OWNER, result.configuration_id)
        assert settings.config["language"] == "en"
        upgrade = await configure(
            env, config=settings.config, configuration_id=result.configuration_id
        )
        assert (upgrade.package_version, upgrade.config["language"]) == ("1.1.0", "en")
        assert (await apply(env, upgrade)).status == "applied"
        assert (await notes_document(env, result.configuration_id))["title"] == "Notes"


@BACKENDS
async def test_a_saved_language_of_a_0_24_setup_does_not_switch_its_document(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", config_actions=True, languages=TWO_LANGUAGES)
        await get(env, "1.0.0")
        config = {"agent_id": ATLAS, "actions": {}, "language": "cs"}
        result = await apply(env, await configure(env, config=config))
        assert result.status == "applied", result.operation_results
        # On 0.24 the ledger had no language and a saved language applied only to a new
        # document, so the saved one can differ from the one the document is in.
        async with env.factory() as db:
            row = await db.scalar(
                sa.select(PackageLedgerRow).where(
                    PackageLedgerRow.configuration_id == result.configuration_id,
                    PackageLedgerRow.resource_key == "document.notes",
                )
            )
            assert row is not None
            row.detail = {key: value for key, value in row.detail.items() if key != "language"}
            configuration = await db.get(PackageConfigurationRow, result.configuration_id)
            assert configuration is not None
            configuration.config = {**configuration.config, "language": "en"}
            await db.commit()

        same = await configure(
            env, config={**config, "language": "en"}, configuration_id=result.configuration_id
        )
        assert {op.action for op in same.operations} == {"noop"}
        switched = await configure(env, config=config, configuration_id=result.configuration_id)
        (document,) = [op for op in switched.operations if op.resource_key == "document.notes"]
        assert document.action == "update"


@BACKENDS
@pytest.mark.parametrize(
    ("language", "heading"), [("en", "Notes"), ({"$eval": "'c' + 's'"}, "Poznámky")]
)
async def test_a_release_with_labels_files_plans_and_renders_as_on_0_24(
    tmp_path: Path, backend: str, language: Any, heading: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await publish(env, tmp_path, "1.0.0", config_actions=True, legacy_labels=language)
        await get(env, "1.0.0")
        detail = await service(env).get_package(OWNER, PACKAGE_ID)
        assert "language" not in detail.config_schema["properties"]
        plan = await configure(env, config={"agent_id": ATLAS, "actions": {}})
        assert "language" not in plan.config
        result = await apply(env, plan)
        assert result.status == "applied", result.operation_results
        assert await notes_document(env, result.configuration_id) == {
            "title": heading,
            "blocks": [{"type": "markdown", "content": heading}],
        }
        again = await configure(
            env,
            config={"agent_id": ATLAS, "actions": {}},
            configuration_id=result.configuration_id,
        )
        assert {op.action for op in again.operations} == {"noop"}


# -- taking over a picked document (E1) ------------------------------------------------


async def notes_sql(env: PackageEnv, lineage: str, sql: str) -> list[dict[str, Any]]:
    return list((await LiveReader(env.factory, env.store, OWNER).sql({"n": lineage}, sql))["rows"])


async def revisions(env: PackageEnv, lineage: str) -> list[str]:
    async with env.factory() as db:
        return sorted(
            await db.scalars(
                sa.select(ArtifactRecordRow.artifact_id).where(
                    sa.or_(
                        ArtifactRecordRow.lineage_id == lineage,
                        ArtifactRecordRow.artifact_id == lineage,
                    )
                )
            )
        )
