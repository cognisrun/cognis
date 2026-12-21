"""What an installed app owns: Trash refuses it, its structure changes only through the app.

While a setup is installed, its documents, data files, workflows and schedules belong to the
app, created or adopted. Trash and delete refuse them, a revision of its documents, a schema
change of its data, and an edit or delete of its workflows and schedules are refused unless
the package applier makes them; rows, document actions and pausing a schedule stay allowed.
Removing the setup with ``trash_data`` moves its documents and data to Trash, keeping what
something outside the app uses or shares. Every test runs on SQLite and, with
``COGNIS_TEST_POSTGRES_URL``, on PostgreSQL.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackagePlanRequest
from cognis.core import content_lifecycle as lifecycle_module
from cognis.core.artifact_revisions import ContentActor, write_artifact_document
from cognis.core.content_dependencies import RichPurposeChecker
from cognis.core.content_lifecycle import (
    ContentInUseError,
    ContentLifecycleService,
    LifecycleActor,
)
from cognis.core.data_sql import controller_sql
from cognis.core.deliverable_authoring import resolve_deliverable_authoring
from cognis.core.deliverable_writes import publish_human_rich_document, write_deliverable_document
from cognis.core.packages import releases
from cognis.core.packages.live import owner_actor
from cognis.core.packages.ownership import OwnedByAppError
from cognis.core.packages.planner import PackageError
from cognis.core.packages.service import PackageRuntime, PackageService
from cognis.core.schedule_management import delete_user_schedule
from cognis.core.workflow_management import (
    create_user_workflow,
    delete_user_workflow,
    update_user_workflow,
)
from cognis.models.deliverable import ArtifactRevisionError, DeliverableRevisionError
from cognis.store.models import (
    ArtifactRecordRow,
    DeliverableRow,
    DocumentUserGrant,
    PackageConfigurationRow,
    PackageLedgerRow,
    Schedule,
    WorkflowRow,
)
from cognis.store.queries import get_artifact_lineage_head, get_deliverable_lineage_head
from cognis.tools.builtin.schedule import handle_schedule_tool
from tests.unit.instance_package_fixtures import PACKAGE_ID, notes_release
from tests.unit.package_env import ATLAS, OTHER, OWNER, PackageEnv, package_env
from tests.unit.test_package_instances import get, lifecycle, publish_personal
from tests.unit.test_package_make_app import legacy_app, make, publish_document

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
OWNED = "resource_owned_by_app"
# What a refusal says to do instead.
CHANGE_THE_APP = (
    "Change the app instead: export its source, edit it (a document's template is in "
    "documents/), and release a new version for its owner to approve."
)
CHANGED_BY_THE_APP = f"This belongs to app Notes. {CHANGE_THE_APP}"


@pytest.fixture(autouse=True)
def _cold_release_cache() -> None:
    releases._cache.clear()


def trash(env: PackageEnv) -> ContentLifecycleService:
    env.factory.artifact_store = env.store  # type: ignore[attr-defined]
    return ContentLifecycleService(
        session_factory=env.factory,
        artifact_store=env.store,
        purpose_checker=RichPurposeChecker(env.factory, env.store, None),
    )


def packages(env: PackageEnv) -> PackageService:
    """The package service as the controller builds it, with Trash."""
    return PackageService(
        PackageRuntime(
            env.factory,
            env.store,
            env.official_store,
            controller_owner_id="controller:t",
            content_lifecycle=trash(env),
        )
    )


def person(email: str = OWNER) -> LifecycleActor:
    return LifecycleActor(kind="person", email=email)


async def apply(env: PackageEnv, plan: Any) -> Any:
    result = await packages(env).apply_plan(OWNER, plan.plan_id, plan.plan_hash)
    return result


async def remove(env: PackageEnv, package_id: str, configuration_id: str, **extra: Any) -> Any:
    return await packages(env).create_plan(
        OWNER,
        PackagePlanRequest(
            package_id=package_id, action="remove", configuration_id=configuration_id, **extra
        ),
    )


async def ledger(env: PackageEnv, configuration_id: str) -> dict[str, tuple[str, str]]:
    async with env.factory() as db:
        rows = await db.scalars(
            sa.select(PackageLedgerRow).where(PackageLedgerRow.configuration_id == configuration_id)
        )
        return {row.resource_key: (row.kind, row.resource_id) for row in rows}


async def document_head(env: PackageEnv, lineage: str) -> DeliverableRow:
    async with env.factory() as db:
        head = await get_deliverable_lineage_head(db, lineage)
    assert head is not None
    return head


async def file_head(env: PackageEnv, lineage: str) -> ArtifactRecordRow:
    async with env.factory() as db:
        head = await get_artifact_lineage_head(db, lineage)
    assert head is not None
    return head


async def status(env: PackageEnv, model: Any, ref: str) -> str:
    async with env.factory() as db:
        row = await db.get(model, ref)
    return "gone" if row is None else str(row.status)


async def made_app(env: PackageEnv) -> tuple[Any, str]:
    """A legacy app document made into an app: its document, data and writers adopted."""
    app = await legacy_app(env)
    result = await apply(env, (await make(env, app.document)).plan)
    assert result.status == "applied", result
    return app, str(result.configuration_id)


# -- the notes package: a created ledger, document, workflow and schedule --------------------


def ledger_resource(*views: str) -> dict[str, Any]:
    """A DuckDB ledger whose maintenance adds a column, a view and ``views``."""
    return {
        "key": "ledger",
        "kind": "duckdb_artifact",
        "title": "Notes data",
        "alias": "n",
        "create_sql": [
            "CREATE TABLE meta (key VARCHAR PRIMARY KEY, value VARCHAR)",
            "CREATE TABLE notes (id INTEGER PRIMARY KEY, body VARCHAR)",
            "INSERT INTO meta VALUES ('schema_version', '1')",
        ],
        "meta": {"table": "meta", "key_column": "key", "value_column": "value"},
        "version": {"key": "schema_version", "value": "1", "message": "Unknown notes."},
        "maintain": [
            {
                "name": "tags",
                "sql": [
                    "ALTER TABLE n.notes ADD COLUMN IF NOT EXISTS tag VARCHAR",
                    "CREATE OR REPLACE VIEW n.tagged AS SELECT id, body, tag FROM notes "
                    "WHERE tag IS NOT NULL",
                    *views,
                ],
                "digest_row": "tags_digest",
            }
        ],
    }


async def publish(env: PackageEnv, tmp_path: Path, version: str, **package: Any) -> None:
    data = notes_release(tmp_path / version, version, config_actions=True, **package)
    await publish_personal(env, data, owner=OWNER)


async def notes_app(
    env: PackageEnv, tmp_path: Path, *extra: dict[str, Any], **package: Any
) -> tuple[str, dict[str, tuple[str, str]]]:
    """The notes package installed: its configuration and ledger. ``extra`` are more
    resources, after its data."""
    await publish(env, tmp_path, "1.0.0", resources=[ledger_resource(), *extra], **package)
    await get(env, "1.0.0")
    result = await apply(env, await configure(env))
    assert result.status == "applied", result
    configuration_id = str(result.configuration_id)
    return configuration_id, await ledger(env, configuration_id)


async def configure(env: PackageEnv, configuration_id: str | None = None) -> Any:
    return await packages(env).create_plan(
        OWNER,
        PackagePlanRequest.model_validate(
            {
                "package_id": PACKAGE_ID,
                "action": "configure",
                "config": {"agent_id": ATLAS, "actions": {}},
                **({"configuration_id": configuration_id} if configuration_id else {}),
            }
        ),
    )


async def update_to(
    env: PackageEnv, tmp_path: Path, configuration_id: str, version: str, **package: Any
) -> Any:
    """Publish ``version``, move the owner's copy to it and plan the setup onto it."""
    await publish(env, tmp_path, version, **package)
    await lifecycle(env).update(OWNER, PACKAGE_ID, version)
    return await configure(env, configuration_id)


def assert_owned(details: dict[str, Any], app: str, configuration_id: str) -> None:
    assert (details["app"], details["configuration_id"]) == (app, configuration_id)


# -- Trash --------------------------------------------------------------------------------


@BACKENDS
async def test_trash_refuses_what_an_installed_app_owns(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        app, configuration_id = await made_app(env)
        head = await document_head(env, app.document)
        data = await file_head(env, app.data)

        for kind, ref in (("deliverable", head.deliverable_id), ("artifact", data.artifact_id)):
            with pytest.raises(ContentInUseError) as refused:
                await trash(env).trash(person(), kind, ref)
            assert refused.value.code == OWNED
            assert refused.value.message == "Used by app Káva. Uninstall it first."
            assert_owned(refused.value.details, "Káva", configuration_id)
        # The preview says so too, before anyone tries.
        impact = await trash(env).deletion_impact(person(), "deliverable", head.deliverable_id)
        assert [(use.user_kind, use.title) for use in impact.in_use] == [("app", "Káva")]
        assert await status(env, DeliverableRow, head.deliverable_id) != "trashed"

        removal = await remove(env, "local.alice.kava", configuration_id)
        assert (await apply(env, removal)).status == "applied"

        # Uninstalled: they are the person's own again. Trash takes the document; the data
        # stays only for its other users (its workflows), no longer for the app.
        await trash(env).trash(person(), "deliverable", head.deliverable_id)
        assert await status(env, DeliverableRow, head.deliverable_id) == "trashed"
        with pytest.raises(ContentInUseError) as used:
            await trash(env).trash(person(), "artifact", data.artifact_id)
        assert used.value.code == "in_use"
        assert "app" not in {use.user_kind for use in used.value.uses}


# -- documents ----------------------------------------------------------------------------


async def revise(env: PackageEnv, head: DeliverableRow, *, agent: bool) -> DeliverableRow:
    payload = {
        "type": "report",
        "title": "Notes",
        "blocks": [{"type": "markdown", "content": "Mine."}],
    }
    if not agent:
        return await publish_human_rich_document(
            session_factory=env.factory,
            artifact_store=env.store,
            owner_email=OWNER,
            execution_agent_id=ATLAS,
            payload=payload,
            deliverable_id=f"dlv_{uuid.uuid4().hex}",
            supersedes=head.deliverable_id,
        )
    conversation = env.conversations[ATLAS]
    authoring = await resolve_deliverable_authoring(
        {"action": "rich", "payload": payload, "supersedes": head.deliverable_id},
        session_factory=env.factory,
        artifact_store=env.store,
        owner_email=OWNER,
        conversation_id=conversation,
        agent_id=ATLAS,
    )
    return await write_deliverable_document(
        session_factory=env.factory,
        artifact_store=env.store,
        actor=ContentActor(OWNER, ATLAS, conversation, None),
        turn_id=None,
        step_run_id=None,
        authoring=authoring,
    )


@BACKENDS
async def test_only_the_app_revises_its_document(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id, resources = await notes_app(env, tmp_path)
        lineage = resources["document.notes"][1]
        head = await document_head(env, lineage)

        for agent in (True, False):
            with pytest.raises(DeliverableRevisionError) as refused:
                await revise(env, head, agent=agent)
            assert refused.value.code == OWNED
            assert str(refused.value) == CHANGED_BY_THE_APP
            assert_owned(refused.value.to_tool_result(), "Notes", configuration_id)
        assert (await document_head(env, lineage)).deliverable_id == head.deliverable_id

        # The app's next version revises it through its plan.
        extra = [{"type": "markdown", "content": "Version two."}]
        update = await update_to(env, tmp_path, configuration_id, "1.1.0", blocks=extra)
        assert ("rich_document", "update") in {(op.kind, op.action) for op in update.operations}
        assert (await apply(env, update)).status == "applied"
        revised = await document_head(env, lineage)
        assert revised.revision == head.revision + 1

        assert (
            await apply(env, await remove(env, PACKAGE_ID, configuration_id))
        ).status == "applied"
        mine = await revise(env, revised, agent=True)
        assert mine.lineage_id == lineage and mine.revision == revised.revision + 1


# -- data ---------------------------------------------------------------------------------


async def sql(
    env: PackageEnv, lineage: str, statements: Any, *, commit: bool = True
) -> dict[str, Any]:
    arguments: dict[str, Any] = {"sources": {"n": lineage}, "sql": statements}
    if commit:
        arguments["commit"] = "test"
    result = await controller_sql(
        arguments,
        factory=env.factory,
        store=env.store,
        actor=owner_actor(OWNER),
        call_id=f"call-{json.dumps(statements)}-{datetime.now(UTC).timestamp()}",
    )
    value: dict[str, Any] = json.loads(result.output)
    value["is_error"] = result.is_error
    return value


SCHEMA_CHANGES = [
    "CREATE TABLE n.extra (x INTEGER)",
    "CREATE TABLE IF/**/NOT EXISTS n.extra (x INTEGER)",
    'CREATE TABLE "N".extra (x INTEGER)',
    "create or replace view n.everything as select * from notes",
    "ALTER TABLE n.notes ADD COLUMN mood VARCHAR",
    "ALTER TABLE n.notes RENAME COLUMN body TO text",
    "ALTER TABLE n.notes DROP COLUMN tag",
    "DROP VIEW n.tagged",
    "DROP TABLE IF EXISTS n.notes",
    ["SELECT 1", "-- a comment\nDROP VIEW n.tagged"],
    "INSERT INTO n.notes VALUES (9, 'x', NULL); CREATE VIEW n.v AS SELECT 1 AS one",
]


@BACKENDS
async def test_rows_of_an_app_ledger_change_but_its_schema_only_through_the_app(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id, resources = await notes_app(env, tmp_path)
        lineage = resources["ledger"][1]

        # Rows: an agent's feed, a person's edit.
        written = await sql(
            env,
            lineage,
            [
                "INSERT INTO n.notes VALUES (1, 'Milk', 'shop')",
                "UPDATE n.notes SET body = 'Oat milk' WHERE id = 1",
            ],
        )
        assert not written["is_error"], written
        assert not (await sql(env, lineage, "DELETE FROM n.notes WHERE id = 1"))["is_error"]
        # A working table of the call is not the app's.
        scratch = await sql(
            env, lineage, "CREATE TABLE scratch AS SELECT count(*) AS n FROM n.notes", commit=False
        )
        assert not scratch["is_error"], scratch

        head = (await file_head(env, lineage)).artifact_id
        for statements in SCHEMA_CHANGES:
            refused = await sql(env, lineage, statements)
            assert (refused["code"], refused["source"]) == (OWNED, "n"), statements
            assert refused["message"] == CHANGED_BY_THE_APP
            assert_owned(refused, "Notes", configuration_id)
        assert (await file_head(env, lineage)).artifact_id == head

        # Nor can a whole file be written over it.
        with pytest.raises(ArtifactRevisionError) as replaced:
            await write_artifact_document(
                session_factory=env.factory,
                artifact_store=env.store,
                actor=ContentActor(OWNER, None, None, None, human=True),
                content=(await env.store.async_load(*(await stored(env, head))))[0],
                filename="notes.duckdb",
                mime_type="application/x-duckdb",
                kind="file",
                purpose="user_artifact",
                supersedes=head,
            )
        assert replaced.value.code == OWNED

        # The app's next version changes the schema through its plan.
        update = await update_to(
            env,
            tmp_path,
            configuration_id,
            "1.1.0",
            resources=[ledger_resource("CREATE OR REPLACE VIEW n.recent AS SELECT id FROM notes")],
        )
        assert (await apply(env, update)).status == "applied"
        assert (await sql(env, lineage, "SELECT count(*) AS n FROM n.recent", commit=False))[
            "rows"
        ] == [{"n": 0}]

        assert (
            await apply(env, await remove(env, PACKAGE_ID, configuration_id))
        ).status == "applied"
        assert not (await sql(env, lineage, "CREATE TABLE n.extra (x INTEGER)"))["is_error"]


@BACKENDS
async def test_the_columns_of_an_apps_flat_data_change_only_through_the_app(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        app, configuration_id = await made_app(env)
        # A JSON file is staged as a working table named by its alias.
        for statement in (
            "ALTER TABLE n ADD COLUMN mood VARCHAR",
            "ALTER TABLE temp.main.n ADD COLUMN mood VARCHAR",
        ):
            refused = await sql(env, app.data, statement)
            assert (refused["code"], refused["source"]) == (OWNED, "n"), statement
            assert_owned(refused, "Káva", configuration_id)


async def stored(env: PackageEnv, artifact_id: str) -> tuple[str, str, str]:
    async with env.factory() as db:
        row = await db.get(ArtifactRecordRow, artifact_id)
    assert row is not None
    return row.namespace, row.object_id, row.filename


# -- workflows and schedules ---------------------------------------------------------------


async def schedule_tool(env: PackageEnv, **arguments: Any) -> Any:
    return await handle_schedule_tool(
        "manage_schedules",
        arguments,
        session_factory=env.factory,
        scheduler=None,
        user_email=OWNER,
        agent_id=ATLAS,
        creation_origin="owner_delegated",
    )


@BACKENDS
async def test_an_app_workflow_and_schedule_change_only_through_the_app(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id, resources = await notes_app(env, tmp_path)
        workflow_id = resources["workflow.notes"][1]
        schedule_id = resources["schedule.notes"][1]

        with pytest.raises(OwnedByAppError) as edited:
            await update_user_workflow(
                session_factory=env.factory,
                workflow_id=workflow_id,
                owner_email=OWNER,
                payload={"name": "Mine now"},
            )
        assert_owned(edited.value.payload, "Notes", configuration_id)
        with pytest.raises(OwnedByAppError):
            await delete_user_workflow(
                session_factory=env.factory, workflow_id=workflow_id, owner_email=OWNER
            )
        for change in (
            {"cron_expr": "0 7 * * *"},
            {"task_description": "Write something else."},
            {"delivery_mode": "in_app_notifications"},
            {"vars": {"extra": "1"}},
            {"name": "Renamed"},
        ):
            refused = await schedule_tool(env, action="update", schedule_id=schedule_id, **change)
            assert refused.is_error, change
            assert json.loads(refused.output)["code"] == OWNED, change
        # Pointing it at another workflow of the person's is a change of the app too.
        mine = await create_user_workflow(
            session_factory=env.factory,
            owner_email=OWNER,
            payload={"name": "Mine", "steps": [{"name": "run", "type": "run", "prompt": "Hi."}]},
        )
        refused = await schedule_tool(
            env, action="update", schedule_id=schedule_id, workflow_id=mine.workflow_id
        )
        assert refused.is_error and json.loads(refused.output)["code"] == OWNED, refused.output
        deleted = await schedule_tool(env, action="delete", schedule_id=schedule_id)
        assert (
            deleted.is_error and json.loads(deleted.output)["configuration_id"] == configuration_id
        )
        with pytest.raises(OwnedByAppError):
            await delete_user_schedule(
                session_factory=env.factory,
                scheduler=None,
                notification_service=None,
                owner_email=OWNER,
                schedule_id=schedule_id,
            )

        # Pausing is operational: allowed, and the app's next plan keeps it paused.
        paused = await schedule_tool(env, action="update", schedule_id=schedule_id, enabled=False)
        assert not paused.is_error, paused.output
        again = await configure(env, configuration_id)
        (operation,) = [op for op in again.operations if op.resource_key == "schedule.notes"]
        assert (operation.action, operation.detail) == ("noop", None)
        assert (await apply(env, again)).status == "applied"
        async with env.factory() as db:
            row = await db.get(Schedule, schedule_id)
            assert row is not None and row.enabled is False
        resumed = await schedule_tool(env, action="update", schedule_id=schedule_id, enabled=True)
        assert not resumed.is_error, resumed.output

        # The app's next version changes them through its plan.
        update = await update_to(
            env, tmp_path, configuration_id, "1.1.0", schedule_vars={"tone": "brief"}
        )
        assert ("schedule", "update") in {(op.kind, op.action) for op in update.operations}
        assert (await apply(env, update)).status == "applied"
        async with env.factory() as db:
            row = await db.get(Schedule, schedule_id)
            assert row is not None and row.task_template["vars"] == {"tone": "brief"}

        # A paused schedule stays paused across a version too.
        assert not (
            await schedule_tool(env, action="update", schedule_id=schedule_id, enabled=False)
        ).is_error
        update = await update_to(
            env, tmp_path, configuration_id, "1.2.0", schedule_vars={"tone": "long"}
        )
        assert (await apply(env, update)).status == "applied"
        async with env.factory() as db:
            row = await db.get(Schedule, schedule_id)
            assert (
                row is not None
                and row.enabled is False
                and row.task_template["vars"] == {"tone": "long"}
            )

        # Uninstalling keeps nothing created (as before), and a left workflow is the person's.
        assert (
            await apply(env, await remove(env, PACKAGE_ID, configuration_id))
        ).status == "applied"
        assert await ledger(env, configuration_id) == {}


class _Notifications:
    async def resolve_schedule_action(self, *_args: Any, **_kwargs: Any) -> None:
        return None


@BACKENDS
async def test_a_person_pauses_and_resumes_an_app_schedule_but_edits_it_only_through_the_app(
    tmp_path: Path, backend: str
) -> None:
    import httpx
    from fastapi import FastAPI

    from cognis.api.authentication import AuthenticatedUser
    from cognis.api.routes.schedules import router

    async with package_env(tmp_path, backend) as env:
        configuration_id, resources = await notes_app(env, tmp_path)
        schedule_id = resources["schedule.notes"][1]
        app = FastAPI()
        app.include_router(router)
        app.state.session_factory = env.factory
        app.state.notification_service = _Notifications()
        app.state.step_profile_registry = None

        @app.middleware("http")
        async def authenticate(request, call_next):  # type: ignore[no-untyped-def]
            request.state.user = AuthenticatedUser(OWNER, "user", auth_type="session")
            return await call_next(request)

        async def enabled() -> bool:
            async with env.factory() as db:
                row = await db.get(Schedule, schedule_id)
                assert row is not None
                return row.enabled

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            path = f"/api/v1/schedules/{schedule_id}"
            paused = await client.post(f"{path}/disable")
            assert paused.status_code == 200, paused.text
            assert await enabled() is False
            resumed = await client.post(f"{path}/enable")
            assert resumed.status_code == 200, resumed.text
            assert await enabled() is True
            # The edit form may send the pause alone.
            paused = await client.put(path, json={"enabled": False})
            assert paused.status_code == 200, paused.text
            assert await enabled() is False

            for change in (
                {"cron_expr": "0 7 * * *"},
                {"task_template": {"title": "Mine", "description": "Something else."}},
            ):
                refused = await client.put(path, json=change)
                assert refused.status_code == 409, (change, refused.text)
                detail = refused.json()["detail"]
                assert detail["code"] == OWNED
                assert detail["details"]["configuration_id"] == configuration_id
            deleted = await client.delete(path)
            assert (deleted.status_code, deleted.json()["detail"]["code"]) == (409, OWNED)

        # The app's next plan keeps the person's pause and does not let go of the schedule.
        again = await configure(env, configuration_id)
        (operation,) = [op for op in again.operations if op.resource_key == "schedule.notes"]
        assert (operation.action, operation.detail) == ("noop", None)
        assert (await apply(env, again)).status == "applied"
        assert await enabled() is False
        assert (await ledger(env, configuration_id))["schedule.notes"][1] == schedule_id


@BACKENDS
async def test_an_adopted_schedule_is_the_persons_again_after_uninstall(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        app, configuration_id = await made_app(env)

        refused = await schedule_tool(
            env, action="update", schedule_id=app.restock_schedule, cron_expr="0 7 * * *"
        )
        assert json.loads(refused.output)["code"] == OWNED
        with pytest.raises(OwnedByAppError):
            await update_user_workflow(
                session_factory=env.factory,
                workflow_id=app.restock,
                owner_email=OWNER,
                payload={"name": "Mine"},
            )

        assert (
            await apply(env, await remove(env, "local.alice.kava", configuration_id))
        ).status == "applied"
        changed = await schedule_tool(
            env, action="update", schedule_id=app.restock_schedule, cron_expr="0 7 * * *"
        )
        assert not changed.is_error, changed.output
        await update_user_workflow(
            session_factory=env.factory,
            workflow_id=app.restock,
            owner_email=OWNER,
            payload={"name": "Mine"},
        )
        assert not (
            await schedule_tool(env, action="delete", schedule_id=app.restock_schedule)
        ).is_error


# -- uninstall with the app's data --------------------------------------------------------


@BACKENDS
async def test_uninstall_with_data_moves_it_to_trash_and_keeps_what_others_use(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        app, configuration_id = await made_app(env)
        # A document outside the app reads the app's data.
        outside = await publish_document(
            env,
            {
                "type": "report",
                "title": "Pantry",
                "data_sources": {"coffee": {"artifact": app.data}},
                "blocks": [{"type": "markdown", "content": "Everything in the pantry."}],
            },
            "7",
        )

        removal = await remove(env, "local.alice.kava", configuration_id, trash_data=True)

        by_id = {op.resource_id: op for op in removal.operations}
        assert (by_id[app.document].action, by_id[app.data].action) == ("trash", "kept")
        # Its readers stay: the outside document, and the workflows and schedule that remain.
        assert by_id[app.data].summary == (
            "Stays: still used by 1 document, 1 schedule and 2 workflows."
        )
        # Workflows and schedules are let go as they are, as every removal does.
        assert {by_id[ref].action for ref in (app.restock, app.restock_schedule)} == {"kept"}
        # Without the option nothing goes to Trash.
        plain = await remove(env, "local.alice.kava", configuration_id)
        assert "trash" not in {op.action for op in plain.operations}

        head = await document_head(env, app.document)
        result = await apply(env, removal)

        assert result.status == "applied", result
        assert await ledger(env, configuration_id) == {}
        assert await status(env, DeliverableRow, head.deliverable_id) == "trashed"
        assert (
            await status(env, ArtifactRecordRow, (await file_head(env, app.data)).artifact_id)
            != "trashed"
        )
        assert (await document_head(env, outside)).status != "trashed"
        page = await trash(env).list_trash(person())
        (entry,) = [item for item in page.entries if item.lineage_id == app.document]
        # Restorable for the whole Trash period, never purged at once.
        purge_after = entry.purge_after.replace(tzinfo=entry.purge_after.tzinfo or UTC)
        assert purge_after > datetime.now(UTC) + timedelta(days=1)
        assert (entry.state, entry.actor_kind, entry.actor_email) == ("trashed", "person", OWNER)

        restored = await trash(env).restore(person(), entry.trash_id)
        assert restored.head_id == head.deliverable_id
        assert await status(env, DeliverableRow, head.deliverable_id) != "trashed"


@BACKENDS
async def test_uninstall_with_data_keeps_what_is_shared(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration_id, resources = await notes_app(env, tmp_path)
        document = resources["document.notes"][1]
        data = resources["ledger"][1]
        async with env.factory() as db:
            db.add(
                DocumentUserGrant(
                    kind="deliverable",
                    lineage_id=document,
                    principal_email=OTHER,
                    owner_email=OWNER,
                    updated_at=datetime.now(UTC),
                )
            )
            await db.commit()

        removal = await remove(env, PACKAGE_ID, configuration_id, trash_data=True)
        by_key = {op.resource_key: op for op in removal.operations}
        assert (by_key["document.notes"].action, by_key["document.notes"].summary) == (
            "kept",
            "Stays: shared with 1 person.",
        )
        assert by_key["ledger"].action == "trash"
        result = await apply(env, removal)

        assert result.status == "applied", result
        assert (await document_head(env, document)).status != "trashed"
        async with env.factory() as db:
            statuses = set(
                await db.scalars(
                    sa.select(ArtifactRecordRow.status).where(
                        sa.func.coalesce(
                            ArtifactRecordRow.lineage_id, ArtifactRecordRow.artifact_id
                        )
                        == data
                    )
                )
            )
        assert statuses == {"trashed"}


@BACKENDS
async def test_uninstall_with_data_keeps_what_became_used_after_review(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        app, configuration_id = await made_app(env)
        removal = await remove(env, "local.alice.kava", configuration_id, trash_data=True)
        assert {op.action for op in removal.operations if op.resource_id == app.document} == {
            "trash"
        }
        # A document starts to link to the app's document after the review.
        head = await document_head(env, app.document)
        link = f"[Coffee](/api/v1/deliverables/{head.deliverable_id})"
        await publish_document(
            env,
            {
                "type": "report",
                "title": "Links",
                "blocks": [{"type": "markdown", "content": link}],
            },
            "8",
        )
        await trash(env).run_once()

        result = await apply(env, removal)

        assert result.status != "applied"
        assert (await document_head(env, app.document)).status != "trashed"
        # Nothing was let go either: the app still holds it.
        assert (await ledger(env, configuration_id))["document"] == ("rich_document", app.document)


@BACKENDS
async def test_only_an_uninstall_plan_moves_data_to_trash(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        app, configuration_id = await made_app(env)
        with pytest.raises(Exception) as refused:
            await packages(env).create_plan(
                OWNER,
                PackagePlanRequest(
                    package_id="local.alice.kava",
                    action="configure",
                    configuration_id=configuration_id,
                    trash_data=True,
                ),
            )
        assert getattr(refused.value, "code", None) == "invalid_request"


@BACKENDS
async def test_an_uninstall_ignores_only_documents_really_in_trash(
    tmp_path: Path, backend: str
) -> None:
    from cognis.core.content_dependencies import TrashSet, content_uses
    from cognis.core.packages.ownership import ApplyClaim, AppRelease

    async with package_env(tmp_path, backend) as env:
        app, configuration_id = await made_app(env)
        data = await file_head(env, app.data)
        targets = TrashSet(
            artifact_ids=frozenset({data.artifact_id}), artifact_lineages=frozenset({app.data})
        )
        going = frozenset({app.document, app.data})

        async def documents_using(release: AppRelease) -> set[str]:
            async with env.factory() as db:
                uses = await content_uses(db, targets, release=release)
            return {use.user_id for use in uses if use.user_kind == "document"}

        # A plan counts the app's document as gone before its data.
        preview = AppRelease(configuration_id, going, before=frozenset({app.document}))
        assert await documents_using(preview) == set()
        # The applier does only once it really is in Trash: a step that failed or a
        # restore leaves it live, and its use of the data counts again.
        applying = AppRelease(
            configuration_id,
            going,
            before=frozenset({app.document}),
            claim=ApplyClaim("pplan_x", "token"),
        )
        head = await document_head(env, app.document)
        assert await documents_using(applying) == {head.deliverable_id}

        assert (
            await apply(env, await remove(env, "local.alice.kava", configuration_id))
        ).status == "applied"
        await trash(env).trash(person(), "deliverable", head.deliverable_id)
        assert await documents_using(applying) == set()


@BACKENDS
async def test_uninstall_with_data_ignores_the_schedules_it_deletes(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        # The app's own schedule watches its data; the uninstall deletes it first.
        await publish(
            env,
            tmp_path,
            "1.0.0",
            ledger=True,
            grant={"$eval": "res.ledger.id"},
            triggers=[{"$eval": "res.ledger.id"}],
        )
        await get(env, "1.0.0")
        installed = await apply(env, await configure(env))
        assert installed.status == "applied", installed
        configuration_id = str(installed.configuration_id)
        data = (await ledger(env, configuration_id))["ledger"][1]
        removal = await remove(env, PACKAGE_ID, configuration_id, trash_data=True)
        by_key = {op.resource_key: op for op in removal.operations}
        assert (by_key["schedule.notes"].action, by_key["ledger"].action) == ("delete", "trash")

        assert (await apply(env, removal)).status == "applied"
        assert (await file_head_status(env, data)) == {"trashed"}


async def file_head_status(env: PackageEnv, lineage: str) -> set[str]:
    async with env.factory() as db:
        return set(
            await db.scalars(
                sa.select(ArtifactRecordRow.status).where(
                    sa.func.coalesce(ArtifactRecordRow.lineage_id, ArtifactRecordRow.artifact_id)
                    == lineage
                )
            )
        )


@BACKENDS
async def test_trash_refuses_an_apps_picture(tmp_path: Path, backend: str) -> None:
    from tests.unit.content_trash_env import png

    async with package_env(tmp_path, backend) as env:
        configuration_id, resources = await notes_app(
            env, tmp_path, images={"logo": ("logo.png", png(4, 4))}
        )
        (picture,) = [ref for kind, ref in resources.values() if kind == "package_image"]

        with pytest.raises(ContentInUseError) as refused:
            await trash(env).trash(
                person(), "artifact", (await file_head(env, picture)).artifact_id
            )

        assert refused.value.code == OWNED
        assert_owned(refused.value.details, "Notes", configuration_id)


@BACKENDS
async def test_an_apps_database_is_known_by_its_bytes(tmp_path: Path, backend: str) -> None:
    import duckdb

    async with package_env(tmp_path, backend) as env:
        path = tmp_path / "plain"
        with duckdb.connect(str(path)) as connection:
            connection.execute("CREATE TABLE bags (name VARCHAR)")
        record, _ = await write_artifact_document(
            session_factory=env.factory,
            artifact_store=env.store,
            actor=ContentActor(OWNER, ATLAS, None, None),
            content=path.read_bytes(),
            filename="coffee.data",
            mime_type="application/octet-stream",
            kind="file",
            purpose="user_artifact",
            copied_file=True,
        )
        document = await publish_document(
            env,
            {
                "type": "report",
                "title": "Pantry",
                "metadata": {"viewer_identity": {"label": "Pantry", "icon": {"name": "flag"}}},
                "data_sources": {"coffee": {"artifact": record.artifact_id}},
                "blocks": [{"type": "markdown", "content": "Pantry."}],
            },
            "9",
        )
        assert (await apply(env, (await make(env, document)).plan)).status == "applied"

        with pytest.raises(ArtifactRevisionError) as replaced:
            await write_artifact_document(
                session_factory=env.factory,
                artifact_store=env.store,
                actor=ContentActor(OWNER, None, None, None, human=True),
                content=b'{"bags": []}',
                filename="coffee.data",
                mime_type="application/json",
                kind="file",
                purpose="user_artifact",
                supersedes=record.artifact_id,
            )

        assert replaced.value.code == OWNED


@BACKENDS
async def test_a_finished_or_forged_claim_is_not_the_applier(tmp_path: Path, backend: str) -> None:
    from cognis.core.packages.ownership import ApplyClaim
    from cognis.store.models import PackagePlanRow

    async with package_env(tmp_path, backend) as env:
        configuration_id, resources = await notes_app(env, tmp_path)
        head = await document_head(env, resources["document.notes"][1])
        async with env.factory() as db:
            plan = await db.scalar(
                sa.select(PackagePlanRow).where(
                    PackagePlanRow.configuration_id == configuration_id,
                    PackagePlanRow.status == "applied",
                )
            )
            assert plan is not None
            finished = ApplyClaim(plan.plan_id, str(plan.claim_token))

        async def revise_with(claim: ApplyClaim) -> DeliverableRow:
            return await publish_human_rich_document(
                session_factory=env.factory,
                artifact_store=env.store,
                owner_email=OWNER,
                execution_agent_id=ATLAS,
                payload={"type": "report", "title": "Notes", "blocks": []},
                deliverable_id=f"dlv_{uuid.uuid4().hex}",
                supersedes=head.deliverable_id,
                apply_claim=claim,
            )

        for claim in (finished, ApplyClaim(plan.plan_id, "forged")):
            with pytest.raises(DeliverableRevisionError) as refused:
                await revise_with(claim)
            assert refused.value.code == OWNED

        # While a plan of the setup is applying, only its live token is the applier.
        applying = await configure(env, configuration_id)
        async with env.factory() as db:
            row = await db.get(PackagePlanRow, applying.plan_id)
            setup = await db.get(PackageConfigurationRow, configuration_id)
            assert row is not None and setup is not None
            row.status, row.claim_token = "applying", "live-token"
            setup.claim_plan_id = applying.plan_id
            await db.commit()
        with pytest.raises(DeliverableRevisionError):
            await revise_with(ApplyClaim(applying.plan_id, "earlier-token"))
        revised = await revise_with(ApplyClaim(applying.plan_id, "live-token"))
        assert revised.lineage_id == head.lineage_id


@BACKENDS
async def test_an_echo_of_an_older_definition_is_a_change(tmp_path: Path, backend: str) -> None:
    from cognis.core.schedule_management import refuse_app_schedule_change

    async with package_env(tmp_path, backend) as env:
        configuration_id, resources = await notes_app(env, tmp_path)
        schedule_id = resources["schedule.notes"][1]
        async with env.factory() as db:
            stale = await db.get(Schedule, schedule_id)
            assert stale is not None
            db.expunge(stale)
        # The app's next version changes the schedule after the caller read it.
        update = await update_to(
            env, tmp_path, configuration_id, "1.1.0", schedule_vars={"tone": "brief"}
        )
        assert (await apply(env, update)).status == "applied"

        async with env.factory() as db:
            with pytest.raises(OwnedByAppError):
                await refuse_app_schedule_change(
                    db, stale, {"task_template": stale.task_template, "enabled": True}
                )


@BACKENDS
async def test_an_implied_profile_change_is_a_change(tmp_path: Path, backend: str) -> None:
    from cognis.core.schedule_management import write_schedule_update

    async with package_env(tmp_path, backend) as env:
        configuration_id, resources = await notes_app(env, tmp_path)
        schedule_id = resources["schedule.notes"][1]
        async with env.factory() as db:
            row = await db.get(Schedule, schedule_id)
            assert row is not None
            row.agent_profile_id = "deep"
            await db.commit()

        async with env.factory() as db:
            existing = await db.get(Schedule, schedule_id)
            # Echoing the agent alone would clear the app's profile.
            with pytest.raises(OwnedByAppError):
                await write_schedule_update(
                    db, existing, {"agent_id": existing.agent_id}, owner_email=OWNER
                )


def reading_its_data() -> dict[str, Any]:
    """The notes document shows the app's data; its agent may read it."""
    return {
        "grant": {"$eval": "res.ledger.id"},
        "rich": {"data_sources": {"n": {"artifact": "art_" + "0" * 32}}},
        "patches": [
            {
                "op": "replace",
                "path": "/data_sources/n/artifact",
                "value": {"$eval": "res.ledger.id"},
            }
        ],
    }


@BACKENDS
async def test_a_failed_uninstall_keeps_the_workflows_of_a_document_it_kept(
    tmp_path: Path, backend: str
) -> None:
    from tests.unit.test_package_boundary import dashboard_running_extra

    async with package_env(tmp_path, backend) as env:
        # The app's dashboard has an action that runs the app's extra workflow.
        configuration_id, workflow_id = await dashboard_running_extra(env, tmp_path)
        document = (await ledger(env, configuration_id))["document.notes"][1]
        removal = await remove(env, PACKAGE_ID, configuration_id, trash_data=True)
        keys = [op.resource_key for op in removal.operations]
        # Its action's workflow goes only right after the document.
        assert keys.index("document.notes") < keys.index("workflow.extra")
        (trashed,) = [op for op in removal.operations if op.resource_key == "document.notes"]
        assert "actions will not run again" in trashed.summary
        # Shared after the review: the document stays, so must the workflow it runs.
        async with env.factory() as db:
            db.add(
                DocumentUserGrant(
                    kind="deliverable",
                    lineage_id=document,
                    principal_email=OTHER,
                    owner_email=OWNER,
                    updated_at=datetime.now(UTC),
                )
            )
            await db.commit()

        assert (await apply(env, removal)).status != "applied"

        assert (await document_head(env, document)).status != "trashed"
        async with env.factory() as db:
            assert await db.get(WorkflowRow, workflow_id) is not None


async def test_a_restore_waits_for_an_uninstall_moving_what_it_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, "postgres") as env:
        # Two app documents read the app's data: the first goes alone (the second still
        # uses the data), the second takes the data with it.
        reading = reading_its_data()
        grant = {
            "key": "reader",
            "kind": "artifact_grant",
            "artifact": reading.pop("grant"),
            "agent_id": {"$eval": "config.agent_id"},
            "permission": "read",
        }
        index = {
            "key": "document.index",
            "kind": "rich_document",
            "template": "documents/notes.json",
            "execution_agent": {"$eval": "config.agent_id"},
            "patches": reading["patches"],
        }
        configuration_id, resources = await notes_app(env, tmp_path, grant, index, **reading)
        document, data = resources["document.index"][1], resources["ledger"][1]
        data_head = (await file_head(env, data)).artifact_id
        removal = await remove(env, PACKAGE_ID, configuration_id, trash_data=True)
        going = [op.resource_key for op in removal.operations if op.action == "trash"]
        assert going.index("document.index") < going.index("document.notes")
        # The uninstall holds the data in its own Trash step's locks, both documents in
        # Trash. (A restore between two steps is seen by the next: it keeps the data.)
        pause = Pause(
            lifecycle_module.content_uses,
            lambda session, targets, release=None, **kwargs: (
                data_head in targets.artifact_ids
                and not targets.deliverable_ids
                and release is not None
            ),
        )
        monkeypatch.setattr(lifecycle_module, "content_uses", pause)
        removing = asyncio.create_task(apply(env, removal))
        restoring = None
        try:
            await asyncio.wait_for(pause.reached.wait(), timeout=30)
            page = await trash(env).list_trash(person())
            (entry,) = [item for item in page.entries if item.lineage_id == document]
            restoring = asyncio.create_task(trash(env).restore(person(), entry.trash_id))
            done, _ = await asyncio.wait({restoring}, timeout=0.5)
            assert not done, "the restore did not wait for the uninstall moving its data"
        finally:
            await settle(pause, removing, restoring)

        # The uninstall went first; the restore follows, with the data in Trash.
        assert removing.result().status == "applied", removing.result().operation_results
        assert restoring is not None and restoring.exception() is None
        assert (await document_head(env, document)).status != "trashed"
        assert await file_head_status(env, data) == {"trashed"}


@BACKENDS
async def test_an_apps_workflow_stays_out_of_projects(tmp_path: Path, backend: str) -> None:
    from cognis.core.workflow_management import refuse_app_workflow_binding

    async with package_env(tmp_path, backend) as env:
        configuration_id, resources = await notes_app(env, tmp_path)
        workflow_id = resources["workflow.notes"][1]

        async with env.factory() as db:
            with pytest.raises(OwnedByAppError) as refused:
                await refuse_app_workflow_binding(db, workflow_id, OWNER)
        assert_owned(refused.value.payload, "Notes", configuration_id)
        # Someone else learns only that an app holds it, not which.
        async with env.factory() as db:
            with pytest.raises(OwnedByAppError) as hidden:
                await refuse_app_workflow_binding(db, workflow_id, OTHER)
        assert hidden.value.payload == {
            "code": OWNED,
            "message": "This belongs to an app. " + CHANGE_THE_APP,
        }
        # A detach from a project it is not in changes nothing and says nothing.
        async with env.factory() as db:
            await refuse_app_workflow_binding(db, workflow_id, OTHER, detach_from="proj_other")

        assert (
            await apply(env, await remove(env, PACKAGE_ID, configuration_id))
        ).status == "applied"
        async with env.factory() as db:
            await refuse_app_workflow_binding(db, workflow_id, OWNER)


# -- Trash against adoption (PostgreSQL row locks) ------------------------------------------


class Pause:
    """Holds a wrapped call after it ran, until released: its caller keeps its locks."""

    def __init__(self, original: Any, when: Any = None) -> None:
        self.original, self.when = original, when
        self.reached, self.release = asyncio.Event(), asyncio.Event()

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        value = await self.original(*args, **kwargs)
        if self.when is None or self.when(*args, **kwargs):
            self.reached.set()
            await self.release.wait()
        return value


async def settle(pause: Pause, *tasks: asyncio.Task[Any] | None) -> None:
    """Never leave a paused transaction behind: it would hold the test schema."""
    pause.release.set()
    await asyncio.gather(*(task for task in tasks if task is not None), return_exceptions=True)


def _locked_document(db: Any, owner: str, kind: str, ref: str, **kwargs: Any) -> bool:
    return bool(kwargs.get("lock")) and kind == "rich_document"


async def test_trash_waits_for_an_adoption_and_then_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.packages import applier

    async with package_env(tmp_path, "postgres") as env:
        app = await legacy_app(env)
        plan = (await make(env, app.document)).plan
        head = await document_head(env, app.document)
        # The adoption of the document holds it under its lineage lock, not yet committed.
        pause = Pause(applier.adoptable, _locked_document)
        monkeypatch.setattr(applier, "adoptable", pause)
        adopting = asyncio.create_task(apply(env, plan))
        trashing = None
        try:
            await asyncio.wait_for(pause.reached.wait(), timeout=30)
            trashing = asyncio.create_task(
                trash(env).trash(person(), "deliverable", head.deliverable_id)
            )
            done, _ = await asyncio.wait({trashing}, timeout=0.5)
            assert not done, "Trash did not wait for the adoption holding the document"
        finally:
            await settle(pause, adopting, trashing)

        assert adopting.result().status == "applied"
        assert trashing is not None
        refused = trashing.exception()
        assert isinstance(refused, ContentInUseError) and refused.code == OWNED
        assert await status(env, DeliverableRow, head.deliverable_id) != "trashed"


async def test_an_adoption_waits_for_trash_and_then_adopts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, "postgres") as env:
        app = await legacy_app(env)
        plan = (await make(env, app.document)).plan
        head = await document_head(env, app.document)
        # Trash holds the document under its locks after its in-use check, not yet committed.
        pause = Pause(lifecycle_module.content_uses)
        monkeypatch.setattr(lifecycle_module, "content_uses", pause)
        trashing = asyncio.create_task(
            trash(env).trash(person(), "deliverable", head.deliverable_id)
        )
        adopting = None
        try:
            await asyncio.wait_for(pause.reached.wait(), timeout=30)
            adopting = asyncio.create_task(apply(env, plan))
            done, _ = await asyncio.wait({adopting}, timeout=0.5)
            assert not done, "the adoption did not wait for Trash holding the document"
        finally:
            await settle(pause, trashing, adopting)

        assert trashing.exception() is None
        assert adopting is not None
        # Refused as stale up front, or failed in its step: either way nothing adopted.
        refused = adopting.exception()
        if refused is None:
            assert adopting.result().status != "applied"
        else:
            assert isinstance(refused, PackageError) and refused.status == 409
        assert await status(env, DeliverableRow, head.deliverable_id) == "trashed"
        async with env.factory() as db:
            held = await db.scalar(
                sa.select(PackageLedgerRow.resource_id).where(
                    PackageLedgerRow.resource_id == app.document
                )
            )
        assert held is None


# -- writers that started before the app ---------------------------------------------------


@BACKENDS
async def test_a_document_a_task_step_still_writes_is_not_adopted(
    tmp_path: Path, backend: str
) -> None:
    from cognis.store.queries import create_deliverable, create_step_run, create_task

    async with package_env(tmp_path, backend) as env:
        app = await legacy_app(env)
        planned = await make(env, app.document)
        # Before the app is applied, a task step starts a new revision of the document:
        # its next write replaces that draft with no revision check.
        async with env.factory() as db:
            await create_task(
                db, task_id="task_coffee", created_by=OWNER, agent_id=ATLAS, title="Coffee"
            )
            await create_step_run(
                db,
                step_run_id="sr_coffee",
                task_id="task_coffee",
                step_name="write",
                step_type="run",
                agent_id=ATLAS,
                conversation_id=env.conversations[ATLAS],
                status="running",
            )
            draft = await create_deliverable(
                db,
                step_run_id="sr_coffee",
                content="A step's draft",
                artifact_store=env.store,
                supersedes_deliverable_id=(await document_head(env, app.document)).deliverable_id,
            )
            await db.commit()
        assert draft.status == "buffered"

        with pytest.raises(PackageError) as stale:
            await apply(env, planned.plan)
        assert (stale.value.status, stale.value.code) == (409, "plan_stale")
        with pytest.raises(PackageError) as refused:
            await make(env, app.document)
        assert refused.value.code == "adopt_invalid"
        assert "still writing" in refused.value.message
        async with env.factory() as db:
            assert await db.scalar(sa.select(sa.func.count()).select_from(PackageLedgerRow)) == 0

        # Once the step's draft is settled (here rejected), the document becomes an app.
        async with env.factory() as db:
            await db.execute(
                sa.update(DeliverableRow)
                .where(DeliverableRow.deliverable_id == draft.deliverable_id)
                .values(status="rejected")
            )
            await db.commit()
        result = await apply(env, (await make(env, app.document)).plan)
        assert result.status == "applied", result


async def session_sql(env: PackageEnv, monkeypatch: pytest.MonkeyPatch) -> Any:
    """``data_sql`` as an agent calls it: the router, an in-process executor and transfers."""
    from types import SimpleNamespace

    import httpx
    from fastapi import FastAPI

    from cognis.api.routes import artifacts, transfers
    from cognis.core.binary_transfers import BinaryTransferService
    from cognis.core.tool_router import ToolRouter
    from cognis.models.agent import AgentDefinition, AgentPermissions
    from cognis.models.session import SessionModel
    from cognis.models.tool import ExecutorHandle, ToolCall, ToolResult
    from cognis.store.queries import create_session
    from cognis.tools.builtin.workflow import DATA_SQL_TOOL
    from cognis.tools.executor.data_sql import handle_data_sql
    from cognis.tools.registry import RegisteredTool, ToolExecutionContext, ToolRegistry
    from cognis.transfers.client import BinaryTransferClient

    app = FastAPI()
    app.state.binary_transfers = BinaryTransferService(env.factory, env.store)
    app.state.session_factory = env.factory
    app.state.artifact_store = env.store
    app.include_router(transfers.router)
    app.include_router(artifacts.router)
    http = httpx.ASGITransport(app=app)
    monkeypatch.setattr(
        BinaryTransferClient, "_http", lambda self: httpx.AsyncClient(transport=http)
    )
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=DATA_SQL_TOOL))
    router = ToolRouter(
        guardrails=SimpleNamespace(), session_factory=env.factory, artifact_store=env.store
    )
    agent = AgentDefinition(
        agent_id=ATLAS,
        owner_email=OWNER,
        name="Atlas",
        permissions=AgentPermissions(tool_permissions={"*": "allow"}),
    )
    session = SessionModel(
        session_id=uuid.uuid4().hex,
        user_email=OWNER,
        agent_id=ATLAS,
        conversation_id=env.conversations[ATLAS],
    )
    async with env.factory() as db:
        await create_session(
            db, session.conversation_id, OWNER, ATLAS, session_id=session.session_id
        )
        await db.commit()

    async def transport(call: ToolCall, **kwargs: Any) -> ToolResult:
        return await handle_data_sql(
            call.arguments,
            ToolExecutionContext(
                executor_handle=ExecutorHandle(executor_id="sql-test", executor_type="in_process"),
                runtime_metadata=call.runtime_metadata,
                execution_scope_id=call.execution_scope_id,
            ),
        )

    executor = SimpleNamespace(
        executor_id="sql-test",
        capabilities=SimpleNamespace(binary_transfers=True),
        tool_execute=transport,
    )

    async def run(**arguments: Any) -> dict[str, Any]:
        result = await router.execute(
            ToolCall(name="data_sql", call_id=uuid.uuid4().hex, arguments=arguments),
            session,
            agent,
            registry,
            executor,
        )
        value: dict[str, Any] = json.loads(
            (result.metadata or {}).get("_raw_output", result.output)
        )
        value["is_error"] = result.is_error
        return value

    return run


@BACKENDS
@pytest.mark.parametrize("staged", ["ALTER TABLE n.notes ADD COLUMN mood VARCHAR", None])
async def test_a_session_change_of_tables_staged_before_adoption_does_not_land(
    tmp_path: Path, backend: str, staged: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.artifact_revisions import ContentActor
    from cognis.core.data_sql import controller_sql
    from tests.unit.instance_package_fixtures import LEDGER_SQL
    from tests.unit.test_package_make_app import coffee_document

    async with package_env(tmp_path, backend) as env:
        made = await controller_sql(
            {
                "sql": [*LEDGER_SQL, "INSERT INTO notes VALUES (1, 'Milk')"],
                "save_as": {"format": "duckdb"},
            },
            factory=env.factory,
            store=env.store,
            actor=ContentActor(OWNER, ATLAS, env.conversations[ATLAS], None),
            call_id="notes",
        )
        data = json.loads(made.output)["artifact_id"]
        document = await publish_document(env, coffee_document(data), "1")
        planned = await make(env, document)
        run = await session_sql(env, monkeypatch)
        opened = await run(open={"n": data})
        assert not opened["is_error"], opened
        session = opened["session"]
        # Before the app owns the file: a row, and (or not) a change of its tables.
        statements = ["INSERT INTO n.notes VALUES (2, 'Tea')", *([staged] if staged else [])]
        assert not (await run(session=session, sql=statements))["is_error"]
        assert (await apply(env, planned.plan)).status == "applied"
        head = (await file_head(env, data)).artifact_id

        committed = await run(session=session, commit="after adoption")
        if staged:
            assert committed["is_error"] and committed["code"] == OWNED, committed
            assert (await file_head(env, data)).artifact_id == head
        else:
            # Rows of the app's data stay writable from a session.
            assert not committed["is_error"], committed
            assert (await file_head(env, data)).artifact_id != head
