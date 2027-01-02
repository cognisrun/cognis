"""A configuration's health, computed by the real package service from what Cognis stores."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackageConfigurationDetail
from cognis.core.packages.health import data_ages
from cognis.core.packages.manifest import DataHealthSpec, DuckDBArtifactSpec, bundled_packages
from cognis.core.packages.service import PackageService
from cognis.core.schedule_management import delete_user_schedule, update_user_schedule
from cognis.store.models import (
    PackageConfigurationRow,
    PackageLedgerRow,
    Schedule,
    Task,
)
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
    from tests.unit.test_package_tools import (
        APPROVED_TASK_STEP,
        TASK_STEP,
        schedules,
        tools_for,
    )

    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        tools = tools_for(service)
        setup = await tools["package_plan"](
            {"package_id": "cognis.journal", "action": "configure", "config": NEW_CONFIG},
            TASK_STEP,
        )
        result = await tools["package_apply"](
            {"plan_id": setup["plan_id"], "plan_hash": setup["plan_hash"]}, APPROVED_TASK_STEP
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
async def test_a_schedule_whose_check_keeps_failing_is_an_error(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        service, configuration = await configured(env)
        schedule_id = (await ledger_of(env, configuration))["schedule.collect"]

        async def checked(errors: int, reason: str | None = None) -> dict[str, Any]:
            async with env.factory() as db:
                schedule = await db.get(Schedule, schedule_id)
                assert schedule is not None
                schedule.consecutive_check_errors = errors
                schedule.enabled = reason is None
                schedule.disabled_reason = reason
                await db.commit()
            return await health_of(service, configuration)

        failing = ("error", "task_failed", "schedule.collect", None)
        off = ("warning", "schedule_disabled", "schedule.collect", None)
        assert issues(await checked(1)) == []
        health = await checked(2)
        assert (health["status"], issues(health)) == ("error", [failing])
        assert "keep failing before they start" in health["issues"][0]["message"]
        assert issues(await checked(5, "auto_precheck_failures:5")) == [failing, off]
        # Paused by a person while it failed: off, as they chose.
        assert issues(await checked(2, "disabled_by_user")) == [off]
        assert issues(await checked(0)) == []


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


async def add_run(
    env: PackageEnv,
    *,
    status: str,
    hour: int,
    source_type: str,
    source_ref: str | None,
    workflow_id: str,
    task_vars: dict[str, Any] | None = None,
    outputs: dict[str, Any] | None = None,
    step: str = "plan",
    work: dict[str, str] | None = None,
    step_state: dict[str, Any] | None = None,
) -> str:
    """A task; ``outputs`` are what its one ``step`` reported (with ``step_state``,
    e.g. its error), ``work`` the mapping of the workflow definition it pinned."""
    task_id = f"task_{uuid.uuid4().hex}"
    at = datetime.now(UTC) - timedelta(hours=10) + timedelta(hours=hour)
    async with env.factory() as db:
        db.add(
            Task(
                task_id=task_id,
                title="Run",
                status=status,
                created_by=OWNER,
                agent_id=ATLAS,
                source_type=source_type,
                source_ref=source_ref,
                workflow_id=workflow_id,
                result_data={"vars": task_vars} if task_vars else None,
                # Step outputs live in the workflow state, also for a precheck's steps.
                workflow_state={
                    "effective_workflow_definition": {
                        "steps": [],
                        **({} if work is None else {"work": work}),
                    },
                    "step_outputs": (
                        {}
                        if outputs is None
                        else {
                            step: {"summary": "Planned.", "outputs": outputs, **(step_state or {})}
                        }
                    ),
                },
                created_at=at,
                updated_at=at,
            )
        )
        await db.commit()
    return task_id


@BACKENDS
@pytest.mark.parametrize(
    ("later", "healthy"),
    [
        # A later run of the same workflow and vars repairs the failure, whatever started it.
        ([("completed", "deliverable_action", "wf_sweep", {"mode": "full"}, 2)], True),
        ([("completed", "scheduler", "wf_sweep", {"mode": "full"}, 2)], True),
        # Failing again, another workflow, other vars or an unfinished run do not.
        ([("failed", "deliverable_action", "wf_sweep", {"mode": "full"}, 2)], False),
        ([("completed", "deliverable_action", "wf_other", {"mode": "full"}, 2)], False),
        ([("completed", "deliverable_action", "wf_sweep", {"mode": "delta"}, 2)], False),
        ([("running", "deliverable_action", "wf_sweep", {"mode": "full"}, 2)], False),
        # A success that came before the failure does not.
        ([("completed", "deliverable_action", "wf_sweep", {"mode": "full"}, 0)], False),
        # Each run's pinned definition maps mode to its plan step's output: a quick run
        # that took a person's request for a full sweep reports the mode it ran, so it
        # is the same work. One that ran quick is not, nor is a full run that reports it
        # ran quick, nor an output of the same name from a step `work` does not name.
        # A run whose definition named the step otherwise reads that step.
        ([("completed", "scheduler", "wf_sweep", {"mode": "delta"}, 2, ("plan", "full"))], True),
        ([("completed", "scheduler", "wf_sweep", {"mode": "delta"}, 2, ("plan", "delta"))], False),
        ([("completed", "scheduler", "wf_sweep", {"mode": "full"}, 2, ("plan", "delta"))], False),
        ([("completed", "scheduler", "wf_sweep", {"mode": "delta"}, 2, ("merge", "full"))], False),
        (
            [
                (
                    "completed",
                    "scheduler",
                    "wf_sweep",
                    {"mode": "delta"},
                    2,
                    ("collect", "full"),
                    "collect.mode",
                )
            ],
            True,
        ),
        # A completed run that never reported its mapped mode did unknown work, whatever
        # its vars say. A run from before `work` existed is judged by its vars.
        ([("completed", "scheduler", "wf_sweep", {"mode": "full"}, 2, None)], False),
        ([("completed", "scheduler", "wf_sweep", {"mode": "full"}, 2, None, None)], True),
        # A plan step that failed reported nothing, even if the run went on to complete.
        (
            [
                (
                    "completed",
                    "scheduler",
                    "wf_sweep",
                    {"mode": "delta"},
                    2,
                    ("plan", "full"),
                    "plan.mode",
                    {"error": "Tool 'data_sql' failed."},
                )
            ],
            False,
        ),
        # Nor did one its `when` skipped, whatever fallback outputs it published.
        (
            [
                (
                    "completed",
                    "scheduler",
                    "wf_sweep",
                    {"mode": "delta"},
                    2,
                    ("plan", "full"),
                    "plan.mode",
                    {"metadata": {"skipped": True}},
                )
            ],
            False,
        ),
    ],
)
async def test_a_failed_run_is_repaired_by_a_later_success_of_the_same_work(
    tmp_path: Path, backend: str, later: list[tuple[Any, ...]], healthy: bool
) -> None:
    async with package_env(tmp_path, backend) as env:
        service, configuration = await configured(env)
        schedule = (await ledger_of(env, configuration))["schedule.collect"]
        failed = await add_run(
            env,
            status="failed",
            hour=1,
            source_type="scheduler",
            source_ref=schedule,
            workflow_id="wf_sweep",
            task_vars={"mode": "full"},
            outputs={"mode": "full", "sweep_id": "sw_1"},
            work={"mode": "plan.mode"},
        )
        for status, source_type, workflow_id, task_vars, hour, *reported in later:
            # By default the plan step reports the mode the run was started with, and the
            # run's definition maps mode to plan.mode.
            step, mode = (reported or [("plan", task_vars["mode"])])[0] or ("plan", None)
            mapped = reported[1] if len(reported) > 1 else "plan.mode"
            step_state = reported[2] if len(reported) > 2 else None
            await add_run(
                env,
                status=status,
                hour=hour,
                source_type=source_type,
                source_ref=None,
                workflow_id=workflow_id,
                task_vars=task_vars,
                outputs=None if mode is None else {"mode": mode},
                step=step,
                work=None if mapped is None else {"mode": mapped},
                step_state=step_state,
            )

        health = await health_of(service, configuration)

        assert issues(health) == (
            [] if healthy else [("error", "task_failed", "schedule.collect", failed)]
        )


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


@pytest.mark.parametrize(
    "row",
    [
        {"label": "Mail", "since": "09:05"},
        {"label": None, "since": "09:05", "stale_at": None},
        {"label": "Mail", "since": "09:05", "stale_at": "soon"},
        {"label": "Mail", "since": "09:05", "stale_at": "2026-01-01T10:00:00"},
    ],
)
async def test_a_data_health_answer_without_its_parts_is_refused(row: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        data_ages([row])


@pytest.mark.parametrize(
    "query",
    [
        "SELECT 'Mail' AS label, '09:05' AS since, now()::TIMESTAMP AS stale_at",
        "DELETE FROM j.meta",
        "SELECT nothing FROM j.meta",
    ],
)
async def test_a_broken_health_query_says_nothing_and_breaks_no_other_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    async with package_env(tmp_path) as env:
        service, configuration = await configured(env)
        spec = next(
            item
            for item in bundled_packages()["cognis.journal"].manifest.resources
            if isinstance(item, DuckDBArtifactSpec)
        )
        monkeypatch.setattr(
            spec, "health", DataHealthSpec(sql=query.replace("j.", f"{spec.alias}."))
        )
        assert await health_of(service, configuration) == {"status": "ok", "issues": []}
