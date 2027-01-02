"""Project apps (docs/specs/apps-store.md, P4) through the real services and routes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI, Request, Response
from starlette.middleware.base import RequestResponseEndpoint

from cognis.api.authentication import AuthenticatedUser
from cognis.api.package_models import PackagePlanRequest
from cognis.api.routes.projects import router as projects_router
from cognis.core.packages.catalog import StoreCatalogService
from cognis.core.packages.planner import PackageError
from cognis.core.packages.service import PackageService
from cognis.core.project_management import ProjectManagementService
from cognis.store.models import (
    ArtifactRecordRow,
    DeliverableRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    ProjectAgentRow,
    ProjectWorkflowRow,
    Schedule,
    Task,
)
from cognis.store.queries import create_project, create_project_grant, create_user
from tests.unit.package_env import (
    ATLAS,
    BROOK,
    CEDAR,
    DUNE,
    OTHER,
    OWNER,
    VIEWER,
    PackageEnv,
    package_env,
)
from tests.unit.test_journal_package import JOURNAL, NEW_CONFIG, ledger_of, make_service

pytestmark = pytest.mark.asyncio

BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
PROJECT = "proj_marketing"
OUTSIDER = "dave@example.org"
# OTHER is a project member, VIEWER (carol) a project viewer, OUTSIDER no one.


async def seed_project(env: PackageEnv) -> None:
    """Marketing: Alice owns it, Bob is a member, Carol a viewer; three of Alice's agents work in it."""
    async with env.factory() as db:
        await create_user(db, OUTSIDER, "Dave", "!")
        await create_project(db, owner_email=OWNER, name="Marketing", project_id=PROJECT)
        for email, permission in ((OTHER, "member"), (VIEWER, "viewer")):
            await create_project_grant(
                db,
                project_id=PROJECT,
                granted_by=OWNER,
                grantee_user_email=email,
                permission=permission,
            )
        for agent_id in (ATLAS, BROOK, CEDAR):
            db.add(ProjectAgentRow(project_id=PROJECT, agent_id=agent_id, added_by=OWNER))
        await db.commit()


async def project_plan(service: PackageService, **request: Any) -> Any:
    return await service.create_plan(
        OWNER,
        PackagePlanRequest.model_validate(
            {"package_id": JOURNAL, "project_id": PROJECT, "action": "configure", **request}
        ),
    )


async def configure_in_project(env: PackageEnv) -> tuple[PackageService, str]:
    service = await make_service(env)
    planned = await project_plan(service, config=NEW_CONFIG)
    assert planned.project_id == PROJECT
    result = await service.apply_plan(OWNER, planned.plan_id, planned.plan_hash)
    assert result.status == "applied", [
        (item.index, item.error_code, item.error)
        for item in result.operation_results
        if item.status != "done"
    ]
    assert result.configuration_id is not None
    return service, result.configuration_id


async def ledger_kinds(env: PackageEnv, configuration: str) -> dict[str, list[str]]:
    async with env.factory() as db:
        rows = await db.scalars(
            sa.select(PackageLedgerRow).where(PackageLedgerRow.configuration_id == configuration)
        )
        found: dict[str, list[str]] = {}
        for row in rows:
            found.setdefault(row.kind, []).append(row.resource_id)
    return found


@BACKENDS
async def test_a_project_app_is_created_in_the_project_and_read_by_its_members(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        service, configuration = await configure_in_project(env)
        kinds = await ledger_kinds(env, configuration)

        async with env.factory() as db:
            row = await db.get(PackageConfigurationRow, configuration)
            assert row is not None and row.project_id == PROJECT
            artifacts = list(
                await db.scalars(
                    sa.select(ArtifactRecordRow).where(
                        ArtifactRecordRow.lineage_id.in_(kinds["duckdb_artifact"])
                    )
                )
            )
            documents = list(
                await db.scalars(
                    sa.select(DeliverableRow).where(
                        sa.or_(
                            DeliverableRow.lineage_id.in_(kinds["rich_document"]),
                            DeliverableRow.deliverable_id.in_(kinds["rich_document"]),
                        )
                    )
                )
            )
            schedules = list(
                await db.scalars(
                    sa.select(Schedule).where(Schedule.schedule_id.in_(kinds["schedule"]))
                )
            )
            bound = set(
                await db.scalars(
                    sa.select(ProjectWorkflowRow.workflow_id).where(
                        ProjectWorkflowRow.project_id == PROJECT
                    )
                )
            )
        assert artifacts and {item.project_id for item in artifacts} == {PROJECT}
        assert documents and {item.project_id for item in documents} == {PROJECT}
        assert len(schedules) == 4 and {item.project_id for item in schedules} == {PROJECT}
        assert bound == set(kinds["workflow"]) and bound

        # The owner manages it; a member and a viewer read it; an outsider sees nothing.
        for email, expected in ((OWNER, True), (OTHER, False), (VIEWER, False)):
            (summary,) = await service.list_configurations(email)
            assert (summary.id, summary.project_id, summary.owner_email) == (
                configuration,
                PROJECT,
                OWNER,
            )
            # A reader sees the owner by name, as the account is named in the user table.
            assert summary.owner_name == "Alice"
            assert (await service.get_configuration(email, configuration)).owner_name == "Alice"
            assert summary.can_manage is expected
            assert (await service.get_configuration(email, configuration)).id == configuration
        assert await service.list_configurations(OUTSIDER) == []
        with pytest.raises(PackageError) as refused:
            await service.get_configuration(OUTSIDER, configuration)
        assert (refused.value.status, refused.value.code) == (404, "configuration_not_found")

        # The project filter keeps own configurations of other projects out.
        assert [c.id for c in await service.list_configurations(OTHER, PROJECT)] == [configuration]
        assert await service.list_configurations(OWNER, "proj_other") == []

        assert [
            (app.configuration_id, app.package_id, app.title, app.health_status)
            for app in await service.project_apps(VIEWER, PROJECT)
        ] == [(configuration, JOURNAL, "Journal", "ok")]
        assert await service.project_apps(OUTSIDER, PROJECT) == []


@BACKENDS
async def test_a_member_can_read_a_project_app_but_not_change_it(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        service, configuration = await configure_in_project(env)

        # A member plans nothing for the owner's app, and cannot apply or discard its plans.
        with pytest.raises(PackageError) as no_update:
            await service.create_plan(
                OTHER,
                PackagePlanRequest.model_validate(
                    {
                        "package_id": JOURNAL,
                        "configuration_id": configuration,
                        "action": "remove",
                    }
                ),
            )
        assert (no_update.value.status, no_update.value.code) == (404, "configuration_not_found")
        pending = await project_plan(service, config=NEW_CONFIG)
        with pytest.raises(PackageError) as apply_refused:
            await service.apply_plan(OTHER, pending.plan_id, pending.plan_hash)
        with pytest.raises(PackageError) as discard_refused:
            await service.discard_plan(OTHER, pending.plan_id)
        for refused in (apply_refused, discard_refused):
            assert (refused.value.status, refused.value.code) == (404, "plan_not_found")
        assert (await service.get_plan(OWNER, pending.plan_id)).status == "pending"


@BACKENDS
async def test_one_owner_can_set_up_the_app_in_two_projects_and_personally(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        async with env.factory() as db:
            await create_project(db, owner_email=OWNER, name="Sales", project_id="proj_sales")
            for agent_id in (ATLAS, BROOK, CEDAR):
                db.add(ProjectAgentRow(project_id="proj_sales", agent_id=agent_id, added_by=OWNER))
            await db.commit()
        service = await make_service(env)

        async def apply(**request: Any) -> str:
            planned = await service.create_plan(
                OWNER,
                PackagePlanRequest.model_validate(
                    {"package_id": JOURNAL, "action": "configure", "config": NEW_CONFIG} | request
                ),
            )
            result = await service.apply_plan(OWNER, planned.plan_id, planned.plan_hash)
            assert result.status == "applied", [
                (item.index, item.error_code) for item in result.operation_results
            ]
            assert result.configuration_id is not None
            return (await ledger_of(env, result.configuration_id))["workflow.handler"]

        marketing = await apply(project_id=PROJECT)
        personal = await apply()
        sales = await apply(project_id="proj_sales")

        assert len({marketing, personal, sales}) == 3
        async with env.factory() as db:
            bound = {
                (row.project_id, row.workflow_id)
                for row in await db.scalars(sa.select(ProjectWorkflowRow))
                if row.workflow_id in {marketing, personal, sales}
            }
        assert bound == {(PROJECT, marketing), ("proj_sales", sales)}


async def test_adopting_a_personal_journal_into_a_project_moves_its_schedules_there(
    tmp_path: Path,
) -> None:
    from cognis.core.workflow_registry import WorkflowRegistry
    from tests.unit.journal_package_fixtures import build_legacy_journal

    async with package_env(tmp_path) as env:
        await seed_project(env)
        legacy = await build_legacy_journal(env)
        service = await make_service(env)

        planned = await project_plan(service, action="adopt", adopt={"journal": legacy.journal})
        result = await service.apply_plan(OWNER, planned.plan_id, planned.plan_hash)

        assert result.status == "applied", [
            (item.index, item.error_code) for item in result.operation_results
        ]
        assert result.configuration_id is not None
        ledger = await ledger_of(env, result.configuration_id)
        async with env.factory() as db:
            handler = await db.get(Schedule, ledger["schedule.handler[atlas]"])
        assert handler is not None
        assert (handler.project_id, handler.workflow_id) == (PROJECT, ledger["workflow.handler"])
        resolved = await WorkflowRegistry(env.factory).get(
            handler.workflow_id, owner_email=OWNER, include_disabled=True, project_id=PROJECT
        )
        assert resolved is not None


async def move_schedule(env: PackageEnv, schedule_id: str, project_id: str | None) -> None:
    async with env.factory() as db:
        await db.execute(
            sa.update(Schedule)
            .where(Schedule.schedule_id == schedule_id)
            .values(project_id=project_id)
        )
        await db.commit()


async def add_project(env: PackageEnv, project_id: str, name: str) -> None:
    async with env.factory() as db:
        await create_project(db, owner_email=OWNER, name=name, project_id=project_id)
        await db.commit()


@BACKENDS
async def test_adopting_an_unscoped_schedule_into_a_project_shows_the_move(
    tmp_path: Path, backend: str
) -> None:
    from tests.unit.journal_package_fixtures import build_legacy_journal

    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        legacy = await build_legacy_journal(env)
        service = await make_service(env)

        planned = await project_plan(service, action="adopt", adopt={"journal": legacy.journal})

        moves = {
            op.resource_id: op
            for op in planned.operations
            if op.resource_key.startswith("schedule.")
            and op.resource_id in legacy.schedules.values()
        }
        assert set(moves) == set(legacy.schedules.values()) - {legacy.schedules.get("collect-2")}
        for op in moves.values():
            assert op.action == "update"
            assert any(
                (entry.path, entry.from_, entry.to) == ("/project_id", None, PROJECT)
                for entry in op.diff or []
            )
            assert op.summary.endswith("Moves into Marketing.")


@BACKENDS
async def test_a_schedule_moved_after_review_makes_the_adoption_stale(
    tmp_path: Path, backend: str
) -> None:
    from tests.unit.journal_package_fixtures import build_legacy_journal

    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        await add_project(env, "proj_sales", "Sales")
        legacy = await build_legacy_journal(env)
        service = await make_service(env)
        planned = await project_plan(service, action="adopt", adopt={"journal": legacy.journal})
        await move_schedule(env, legacy.schedules["collect"], "proj_sales")

        with pytest.raises(PackageError) as stale:
            await service.apply_plan(OWNER, planned.plan_id, planned.plan_hash)

        assert (stale.value.status, stale.value.code) == (409, "plan_stale")
        assert (await service.get_plan(OWNER, planned.plan_id)).status == "stale"
        async with env.factory() as db:
            found = dict(
                (
                    await db.execute(
                        sa.select(Schedule.schedule_id, Schedule.project_id).where(
                            Schedule.schedule_id.in_(legacy.schedules.values())
                        )
                    )
                ).all()
            )
            assert (
                await db.scalar(sa.select(sa.func.count()).select_from(PackageConfigurationRow))
                == 0
            )
        assert found[legacy.schedules["collect"]] == "proj_sales"
        assert {
            project
            for schedule, project in found.items()
            if schedule != legacy.schedules["collect"]
        } == {None}


@BACKENDS
async def test_a_schedule_of_another_project_cannot_be_adopted(
    tmp_path: Path, backend: str
) -> None:
    from tests.unit.journal_package_fixtures import build_legacy_journal

    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        await add_project(env, "proj_sales", "Sales")
        legacy = await build_legacy_journal(env)
        await move_schedule(env, legacy.schedules["collect"], "proj_sales")
        service = await make_service(env)

        with pytest.raises(PackageError) as refused:
            await project_plan(service, action="adopt", adopt={"journal": legacy.journal})

        assert (refused.value.status, refused.value.code) == (422, "adopt_invalid")
        assert "belongs to another project" in refused.value.message


@BACKENDS
async def test_a_personal_adoption_plans_no_scope_change(tmp_path: Path, backend: str) -> None:
    from tests.unit.journal_package_fixtures import build_legacy_journal

    async with package_env(tmp_path, backend) as env:
        legacy = await build_legacy_journal(env)
        service = await make_service(env)
        adopted = await service.create_plan(
            OWNER,
            PackagePlanRequest.model_validate(
                {"package_id": JOURNAL, "action": "adopt", "adopt": {"journal": legacy.journal}}
            ),
        )
        assert all(
            "/project_id" not in [entry.path for entry in op.diff or []]
            for op in adopted.operations
        )
        result = await service.apply_plan(OWNER, adopted.plan_id, adopted.plan_hash)
        assert result.status == "applied" and result.configuration_id is not None

        again = await service.create_plan(
            OWNER,
            PackagePlanRequest.model_validate(
                {
                    "package_id": JOURNAL,
                    "action": "configure",
                    "configuration_id": result.configuration_id,
                }
            ),
        )

        assert {op.action for op in again.operations} == {"noop"}


@BACKENDS
async def test_an_agent_unassigned_after_review_stops_the_apply(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        service = await make_service(env)
        planned = await project_plan(service, config=NEW_CONFIG)
        async with env.factory() as db:
            await db.execute(
                sa.delete(ProjectAgentRow).where(
                    ProjectAgentRow.project_id == PROJECT, ProjectAgentRow.agent_id == BROOK
                )
            )
            await db.commit()

        with pytest.raises(PackageError) as refused:
            await service.apply_plan(OWNER, planned.plan_id, planned.plan_hash)

        assert (refused.value.status, refused.value.code) == (422, "agent_not_usable_in_project")
        assert (await service.get_plan(OWNER, planned.plan_id)).status == "pending"
        assert await service.list_configurations(OWNER) == []


@BACKENDS
async def test_the_owner_replans_a_project_app_without_changes(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        service, configuration = await configure_in_project(env)

        again = await service.create_plan(
            OWNER,
            PackagePlanRequest.model_validate(
                {"package_id": JOURNAL, "action": "configure", "configuration_id": configuration}
            ),
        )

        assert again.project_id == PROJECT
        assert {op.action for op in again.operations} == {"noop"}


@BACKENDS
async def test_a_reader_sees_health_without_the_task_they_cannot_read(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        service, configuration = await configure_in_project(env)
        ledger = await ledger_of(env, configuration)
        handler, review = ledger[f"schedule.handler[{ATLAS}]"], ledger["schedule.review"]
        start = datetime.now(UTC) - timedelta(hours=1)
        async with env.factory() as db:
            # A failed run only its creator can read, and a waiting run the project shares.
            for task_id, schedule_id, status, visibility in (
                ("task_private_run", handler, "failed", "private"),
                ("task_shared_run", review, "paused", "project"),
            ):
                db.add(
                    Task(
                        task_id=task_id,
                        title="Scheduled run",
                        status=status,
                        created_by=OWNER,
                        agent_id=ATLAS,
                        source_type="scheduler",
                        source_ref=schedule_id,
                        project_id=PROJECT,
                        visibility=visibility,
                        created_at=start,
                        updated_at=start,
                    )
                )
            await db.commit()

        def seen(detail: Any) -> list[tuple[str, str, str | None]]:
            return [(issue.severity, issue.code, issue.task_id) for issue in detail.health.issues]

        owner = await service.get_configuration(OWNER, configuration)
        assert seen(owner) == [
            ("error", "task_failed", "task_private_run"),
            ("warning", "task_waiting", "task_shared_run"),
        ]
        viewer = await service.get_configuration(VIEWER, configuration)
        assert (viewer.health_status, viewer.health_issue_count) == ("error", 2)
        assert seen(viewer) == [
            ("error", "task_failed", None),
            ("warning", "task_waiting", "task_shared_run"),
        ]
        # The summaries carry health but never a task.
        (listed,) = await service.list_configurations(VIEWER)
        assert (listed.health_status, listed.health_issue_count) == ("error", 2)


@BACKENDS
async def test_a_handler_the_project_does_not_work_with_is_refused(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        service = await make_service(env)
        config = {**NEW_CONFIG, "handlers": [{"agent_id": DUNE}]}

        with pytest.raises(PackageError) as refused:
            await project_plan(service, config=config)

        assert refused.value.status == 422
        assert refused.value.code == "agent_not_usable_in_project"
        assert refused.value.details == {
            "errors": [
                {
                    "path": "/handlers/0/agent_id",
                    "message": "This agent is not assigned to the project.",
                }
            ]
        }
        # The same setup without a project accepts that agent.
        outside = await service.create_plan(
            OWNER,
            PackagePlanRequest.model_validate(
                {"package_id": JOURNAL, "action": "configure", "config": config}
            ),
        )
        assert outside.project_id is None


@BACKENDS
async def test_a_project_is_for_new_setups_by_members_only(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        service, configuration = await configure_in_project(env)

        async def refused(email: str, **request: Any) -> PackageError:
            with pytest.raises(PackageError) as caught:
                await service.create_plan(
                    email,
                    PackagePlanRequest.model_validate(
                        {"package_id": JOURNAL, "action": "configure", "config": NEW_CONFIG}
                        | request
                    ),
                )
            return caught.value

        update = await refused(OWNER, project_id=PROJECT, configuration_id=configuration)
        assert (update.status, update.code) == (422, "invalid_request")
        viewer = await refused(VIEWER, project_id=PROJECT)
        assert (viewer.status, viewer.code) == (403, "project_forbidden")
        outsider = await refused(OUTSIDER, project_id=PROJECT)
        assert (outsider.status, outsider.code) == (404, "project_not_found")
        missing = await refused(OWNER, project_id="proj_missing")
        assert (missing.status, missing.code) == (404, "project_not_found")


@BACKENDS
async def test_the_store_counts_the_configurations_a_user_can_read(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        service, configuration = await configure_in_project(env)
        catalog = StoreCatalogService(service)

        for email, count, status in ((OWNER, 1, "ok"), (VIEWER, 1, "ok"), (OUTSIDER, 0, None)):
            listings = (await catalog.catalog(email)).listings
            assert {
                item.package_id: (item.configuration_count, item.health_status) for item in listings
            } == {
                JOURNAL: (count, status),
                **{
                    f"cognis.{name}": (0, None)
                    for name in (
                        "github",
                        "google-workspace",
                        "linear",
                        "notion",
                        "telegram",
                        "todoist",
                    )
                },
                "cognis.my-day": (0, None),
                "cognis.work-board": (0, None),
            }
            product = await catalog.product(email, JOURNAL)
            assert product is not None
            assert [item.id for item in product.configurations] == (
                [configuration] if count else []
            )


@BACKENDS
async def test_the_project_detail_lists_its_apps(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        await seed_project(env)
        service, configuration = await configure_in_project(env)
        app = FastAPI()
        app.include_router(projects_router)
        app.state.session_factory = env.factory
        app.state.package_service = service
        app.state.project_management_service = ProjectManagementService(env.factory)
        email: dict[str, str] = {}

        @app.middleware("http")
        async def authenticate(request: Request, call_next: RequestResponseEndpoint) -> Response:
            request.state.user = AuthenticatedUser(email["current"], "user")
            return await call_next(request)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            email["current"] = OTHER
            detail = (await client.get(f"/api/v1/projects/{PROJECT}")).json()
            (listed_app,) = detail["apps"]
            assert {
                key: listed_app[key]
                for key in ("configuration_id", "package_id", "title", "health_status")
            } == {
                "configuration_id": configuration,
                "package_id": JOURNAL,
                "title": "Journal",
                "health_status": "ok",
            }
            # What a project tile needs to show the app's icon and launch it.
            assert listed_app["icon_url"].startswith(f"/api/v1/store/packages/{JOURNAL}/versions/")
            assert listed_app["icon_url"].endswith("/media/media/icon.svg")
            assert listed_app["entry"]["kind"] == "deliverable"
            # Other project responses stay light.
            listed = (await client.get("/api/v1/projects")).json()
            assert [item["apps"] for item in listed] == [[]]


async def test_an_apply_after_the_project_was_deleted_is_refused(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        await seed_project(env)
        service = await make_service(env)
        planned = await project_plan(service, config=NEW_CONFIG)
        async with env.factory() as db:
            await db.execute(
                sa.text("UPDATE projects SET status = 'deleted' WHERE project_id = :id"),
                {"id": PROJECT},
            )
            await db.commit()

        with pytest.raises(PackageError) as refused:
            await service.apply_plan(OWNER, planned.plan_id, planned.plan_hash)

        assert (refused.value.status, refused.value.code) == (404, "project_not_found")
