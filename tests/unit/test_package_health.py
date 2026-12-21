"""A configuration's health, computed by the real package service from what Cognis stores."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackageConfigurationDetail
from cognis.core.packages.service import PackageService
from cognis.core.schedule_management import delete_user_schedule, update_user_schedule
from cognis.store.models import PackageConfigurationRow, PackageLedgerRow, Schedule, Task
from cognis.store.queries import get_deliverable_lineage_head
from tests.unit.package_env import ATLAS, BROOK, CEDAR, OWNER, PackageEnv, package_env
from tests.unit.test_journal_package import NEW_CONFIG, ledger_of, make_service, plan

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])


async def configured(env: PackageEnv, config: dict[str, Any] = NEW_CONFIG) -> tuple[Any, str]:
    """The service and a journal configuration applied with ``config``."""
    service = await make_service(env)
    planned = await plan(service, action="configure", config=config)
    result = await service.apply_plan(OWNER, planned.plan_id, planned.plan_hash)
    assert result.status == "applied", result
    assert result.configuration_id is not None
    return service, result.configuration_id


async def health_of(service: PackageService, configuration_id: str) -> dict[str, Any]:
    """The detail's health, checked against the list's summary of the same configuration."""
    detail = await service.get_configuration(OWNER, configuration_id)
    (summary,) = [
        item for item in await service.list_configurations(OWNER) if item.id == configuration_id
    ]
    assert (summary.health_status, summary.health_issue_count) == (
        detail.health.status,
        len(detail.health.issues),
    )
    return detail.health.model_dump()


def issues(health: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [
        (item["severity"], item["code"], item["resource_key"], item["task_id"])
        for item in health["issues"]
    ]


async def disable(env: PackageEnv, schedule_id: str) -> None:
    async def off(db: Any, row: Any) -> dict[str, Any]:
        return {"enabled": False}

    await update_user_schedule(
        session_factory=env.factory,
        scheduler=None,
        notification_service=None,
        owner_email=OWNER,
        schedule_id=schedule_id,
        prepare=off,
    )


@BACKENDS
async def test_agent_setup_needs_owner_approval(tmp_path: Path, backend: str) -> None:
    from tests.unit.test_app_notifications import dashboard_client
    from tests.unit.test_app_notifications import issues as notifications
    from tests.unit.test_package_tools import TASK_STEP, schedules, tools_for

    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        tools = tools_for(service)
        setup = await tools["package_plan"](
            {"package_id": "cognis.journal", "action": "configure", "config": NEW_CONFIG},
            TASK_STEP,
        )
        result = await tools["package_apply"](
            {"plan_id": setup["plan_id"], "plan_hash": setup["plan_hash"]}, TASK_STEP
        )
        assert result["status"] == "applied", result
        configuration = result["configuration_id"]
        ids = sorted(row.schedule_id for row in await schedules(env))
        assert ids
        health = await health_of(service, configuration)
        async with dashboard_client(env, OWNER) as client:
            notice = next(i for i in await notifications(client) if i["kind"] == "app_unhealthy")
            assert notice["action_label"] == "Approve"
            assert notice["action_url"] == f"/apps/{configuration}?approve=1"
        repair = await plan(
            service, action="configure", configuration_id=configuration, config=NEW_CONFIG
        )
        updates = [op for op in repair.operations if op.action == "update"]
        assert len(updates) == len(ids)
        assert all("Restore your approval" in op.summary for op in updates)
        applied = await service.apply_plan(OWNER, repair.plan_id, repair.plan_hash)
        assert applied.status == "applied"
        assert await health_of(service, configuration) == {"status": "ok", "issues": []}
        assert (
            health["status"],
            sorted(
                i["schedule_id"] for i in health["issues"] if i["code"] == "needs_owner_approval"
            ),
            result.get("needs_owner_approval"),
        ) == (
            "error",
            ids,
            {"schedule_ids": ids, "instruction": "Ask the person to approve the app in Cognis"},
        )


@BACKENDS
async def test_a_fresh_configuration_is_ok(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        service, configuration = await configured(env)

        assert await health_of(service, configuration) == {"status": "ok", "issues": []}


@BACKENDS
async def test_a_deleted_schedule_and_a_revoked_grant_are_missing(
    tmp_path: Path, backend: str
) -> None:
    from cognis.core.artifact_sharing import manage_document_shares
    from tests.unit.package_env import as_before_apps_owned_their_resources

    async with package_env(tmp_path, backend) as env:
        service, configuration = await configured(env)
        ledger = await ledger_of(env, configuration)
        with as_before_apps_owned_their_resources():
            await delete_user_schedule(
                session_factory=env.factory,
                scheduler=None,
                notification_service=None,
                owner_email=OWNER,
                schedule_id=ledger["schedule.collect"],
            )
        async with env.factory() as db:
            await manage_document_shares(
                db,
                owner_email=OWNER,
                owner_agent_id=None,
                content_ref=ledger["journal"],
                action="revoke",
                agent_id=BROOK,
                permission="read",
            )
            await db.commit()

        health = await health_of(service, configuration)

        assert health["status"] == "error"
        assert issues(health) == [
            ("error", "resource_missing", f"grant[{BROOK}]", None),
            ("error", "resource_missing", "schedule.collect", None),
        ]
        grant, schedule = health["issues"]
        assert (grant["title"], grant["schedule_id"]) == (
            "Something the app needs is missing",
            None,
        )
        assert grant["message"] == (
            "An agent lost access to the app’s data. Review the setup to restore access."
        )
        assert schedule["schedule_id"] == ledger["schedule.collect"]
        assert schedule["message"] == "A schedule is missing. Review the setup to replace it."


@BACKENDS
async def test_access_short_of_what_the_setup_needs_is_missing(
    tmp_path: Path, backend: str
) -> None:
    from cognis.core.artifact_sharing import manage_document_shares
    from cognis.store.queries import set_agent_status

    async with package_env(tmp_path, backend) as env:
        service, configuration = await configured(env)
        ledger = await ledger_of(env, configuration)
        # The handler may still read the journal, but the setup needs it to write.
        async with env.factory() as db:
            await manage_document_shares(
                db,
                owner_email=OWNER,
                owner_agent_id=None,
                content_ref=ledger["journal"],
                action="grant",
                agent_id=BROOK,
                permission="read",
            )
            await db.commit()

        health = await health_of(service, configuration)

        assert issues(health) == [("error", "resource_missing", f"grant[{BROOK}]", None)]
        # Exactly what a new plan of the setup would put back.
        again = await plan(service, action="configure", configuration_id=configuration)
        repairs = {op.resource_key: op.action for op in again.operations if op.action != "noop"}
        assert repairs == {f"grant[{BROOK}]": "update"}

        # An archived agent keeps its share row but has no access.
        async with env.factory() as db:
            await set_agent_status(db, CEDAR, "archived")
            await db.commit()
        health = await health_of(service, configuration)
        assert issues(health) == [
            ("error", "resource_missing", f"grant[{BROOK}]", None),
            ("error", "resource_missing", f"grant[{CEDAR}]", None),
        ]


@BACKENDS
async def test_a_deleted_entry_document_leaves_the_detail_readable_and_missing(
    tmp_path: Path, backend: str
) -> None:
    from cognis.store.models import DeliverableRow

    async with package_env(tmp_path, backend) as env:
        service, configuration = await configured(env)
        ledger = await ledger_of(env, configuration)
        async with env.factory() as db:
            await db.execute(
                sa.delete(DeliverableRow).where(
                    sa.func.coalesce(DeliverableRow.lineage_id, DeliverableRow.deliverable_id)
                    == ledger["dashboard"]
                )
            )
            await db.commit()

        detail = await service.get_configuration(OWNER, configuration)

        assert detail.entry is not None and detail.entry.title is None
        assert issues(detail.health.model_dump()) == [
            ("error", "resource_missing", "dashboard", None)
        ]
        # The repair is planned from here.
        again = await plan(service, action="configure", configuration_id=configuration)
        assert {op.resource_key: op.action for op in again.operations}["dashboard"] == "create"


@BACKENDS
async def test_an_entry_document_whose_file_is_gone_leaves_the_detail_readable(
    tmp_path: Path, backend: str
) -> None:
    from cognis.store.models import DeliverableRow

    async with package_env(tmp_path, backend) as env:
        service, configuration = await configured(env)
        ledger = await ledger_of(env, configuration)
        async with env.factory() as db:
            row = await get_deliverable_lineage_head(db, ledger["dashboard"])
            assert isinstance(row, DeliverableRow)
            await env.store.async_delete_object(row.storage_namespace, row.storage_object_id)

        detail = await service.get_configuration(OWNER, configuration)

        assert detail.entry is not None and detail.entry.title is None
        # The repair is planned from here: the app writes its document again.
        again = await plan(service, action="configure", configuration_id=configuration)
        assert {op.resource_key: op.action for op in again.operations}["dashboard"] == "update"


@BACKENDS
async def test_the_plan_applied_last_decides_whether_a_schedule_runs(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        service, configuration = await configured(env)
        ledger = await ledger_of(env, configuration)
        quieter = await plan(
            service,
            action="configure",
            configuration_id=configuration,
            config={**NEW_CONFIG, "collector": {"agent_id": ATLAS, "enabled": False}},
        )
        unchanged = await plan(service, action="configure", configuration_id=configuration)
        assert {op.action for op in unchanged.operations} == {"noop"}

        # The plan computed last applies first; the older one still applies after it.
        for planned in (unchanged, quieter):
            result = await service.apply_plan(OWNER, planned.plan_id, planned.plan_hash)
            assert result.status == "applied", result

        async with env.factory() as db:
            collector = await db.get(Schedule, ledger["schedule.collect"])
        assert collector is not None and collector.enabled is False
        assert await health_of(service, configuration) == {"status": "ok", "issues": []}


@BACKENDS
async def test_only_a_schedule_the_setup_wants_running_warns_when_disabled(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        # The setup itself keeps the second handler off.
        config = {
            **NEW_CONFIG,
            "handlers": [{"agent_id": ATLAS}, {"agent_id": BROOK, "enabled": False}],
        }
        service, configuration = await configured(env, config)
        ledger = await ledger_of(env, configuration)
        async with env.factory() as db:
            off = await db.get(Schedule, ledger[f"schedule.handler[{BROOK}]"])
        assert off is not None and off.enabled is False
        assert await health_of(service, configuration) == {"status": "ok", "issues": []}

        await disable(env, ledger["schedule.collect"])

        health = await health_of(service, configuration)
        assert health["status"] == "warning"
        assert issues(health) == [("warning", "schedule_disabled", "schedule.collect", None)]
        async with env.factory() as db:
            schedule = await db.get(Schedule, ledger["schedule.collect"])
        assert schedule is not None
        assert health["issues"][0]["title"] == "Schedule turned off"
        assert health["issues"][0]["schedule_id"] == schedule.schedule_id


@BACKENDS
async def test_the_latest_task_of_each_managed_schedule_counts(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        service, configuration = await configured(env)
        ledger = await ledger_of(env, configuration)
        handler = ledger[f"schedule.handler[{ATLAS}]"]
        collect = ledger["schedule.collect"]
        review = ledger["schedule.review"]
        start = datetime.now(UTC) - timedelta(hours=3)
        runs = [
            # The collector failed once and has run fine since.
            (collect, "failed", 0),
            (collect, "completed", 1),
            # The handler ran fine, then failed.
            (handler, "completed", 0),
            (handler, "failed", 1),
            # The review waits for an answer.
            (review, "paused", 0),
        ]
        task_ids = {}
        async with env.factory() as db:
            for schedule_id, status, hour in runs:
                task_id = f"task_{uuid.uuid4().hex}"
                task_ids[(schedule_id, status)] = task_id
                db.add(
                    Task(
                        task_id=task_id,
                        title="Scheduled run",
                        status=status,
                        created_by=OWNER,
                        agent_id=ATLAS,
                        source_type="scheduler",
                        source_ref=schedule_id,
                        created_at=start + timedelta(hours=hour),
                        updated_at=start + timedelta(hours=hour),
                    )
                )
            await db.commit()

        health = await health_of(service, configuration)

        assert health["status"] == "error"
        assert issues(health) == [
            ("error", "task_failed", f"schedule.handler[{ATLAS}]", task_ids[(handler, "failed")]),
            ("warning", "task_waiting", "schedule.review", task_ids[(review, "paused")]),
        ]
        assert [item["schedule_id"] for item in health["issues"]] == [handler, review]


@BACKENDS
async def test_a_failed_apply_needs_attention(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.packages.applier import Applier

    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        planned = await plan(service, action="configure", config=NEW_CONFIG)
        original = Applier._apply

        async def schedules_unavailable(self: Applier, op: dict[str, object]) -> object:
            if op["kind"] == "schedule":
                raise RuntimeError("schedule store unavailable")
            return await original(self, op)

        monkeypatch.setattr(Applier, "_apply", schedules_unavailable)
        result = await service.apply_plan(OWNER, planned.plan_id, planned.plan_hash)
        monkeypatch.undo()
        assert result.status == "failed" and result.configuration_id is not None

        detail: PackageConfigurationDetail = await service.get_configuration(
            OWNER, result.configuration_id
        )

        assert detail.status == "needs_attention"
        assert detail.status_detail == "Something went wrong while saving the changes."
        assert issues(detail.health.model_dump()) == [("error", "apply_failed", None, None)]
        (issue,) = detail.health.issues
        assert issue.title == "Changes didn’t finish"
        assert (
            issue.message
            == "The last change did not finish. Review the changes again to fix the setup."
        )
        assert "schedule store unavailable" not in issue.message


@BACKENDS
async def test_listing_several_configurations_costs_the_queries_of_one(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        service, configuration = await configured(env)
        statements: list[str] = []

        def count(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
            statements.append(statement)

        async def listed() -> tuple[int, list[str]]:
            statements.clear()
            sa.event.listen(env.engine.sync_engine, "before_cursor_execute", count)
            try:
                summaries = await service.list_configurations(OWNER)
            finally:
                sa.event.remove(env.engine.sync_engine, "before_cursor_execute", count)
            return len(statements), [item.health_status for item in summaries]

        one, health = await listed()
        assert health == ["ok"]
        # Two more configurations over the same live resources.
        async with env.factory() as db:
            row = await db.get(PackageConfigurationRow, configuration)
            ledger = list(
                await db.scalars(
                    sa.select(PackageLedgerRow).where(
                        PackageLedgerRow.configuration_id == configuration
                    )
                )
            )
            assert row is not None
            for _ in range(2):
                copy = f"pcfg_{uuid.uuid4().hex}"
                db.add(
                    PackageConfigurationRow(
                        **{
                            column.name: getattr(row, column.name)
                            for column in PackageConfigurationRow.__table__.columns
                        }
                        | {"configuration_id": copy}
                    )
                )
                await db.flush()
                for item in ledger:
                    db.add(
                        PackageLedgerRow(
                            **{
                                column.name: getattr(item, column.name)
                                for column in PackageLedgerRow.__table__.columns
                            }
                            | {"configuration_id": copy}
                        )
                    )
            await db.commit()

        three, health = await listed()

        assert health == ["ok", "ok", "ok"]
        assert three == one
