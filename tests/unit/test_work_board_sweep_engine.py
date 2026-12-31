"""Work board: the installed sweep through the real workflow engine and step policy.

The package tests run the sweep's SQL directly; these run the workflow the setup
stores, as its schedules do, so the deterministic step policy (side effects,
read-only metadata) and the schedule precheck judge every step.
"""

from __future__ import annotations

import json
from contextlib import nullcontext, suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa

from cognis.api.dashboard_issues import _app_issues
from cognis.core.data_sql import sql_error
from cognis.core.evaluation_runtime import EvaluationRuntime
from cognis.core.packages.live import owner_actor
from cognis.core.rich_data import RichDataService, data_service
from cognis.core.runtime import ResolvedStepRuntime, TransientExecutorUnavailable
from cognis.core.schedule_precheck import PrecheckError, PrecheckIdle, PrecheckWork
from cognis.core.session import SessionManager
from cognis.core.tool_router import ToolRouter
from cognis.core.workflow_registry import WorkflowRegistry
from cognis.models.task import TaskStatus
from cognis.models.tool import EvaluationResult, ToolResult
from cognis.models.workflow import CompletionDeliveryPolicy, StepOutput, WorkflowState
from cognis.store.models import ArtifactRecordRow, PackageLedgerRow, User
from cognis.store.models import Task as TaskRow
from cognis.store.queries import create_project, create_task
from cognis.tools.builtin.artifact_tools import ARTIFACT_GET_METADATA_TOOL
from cognis.tools.builtin.workflow import DATA_SQL_TOOL
from cognis.tools.executor.definitions import PYTHON_EXECUTE_TOOL
from cognis.tools.registry import RegisteredTool, ToolRegistry
from tests.unit.package_env import ATLAS, OWNER, package_env
from tests.unit.test_journal_package import make_service
from tests.unit.test_package_work_board import agent, config, plan, refreshing, resources_of, sql
from tests.unit.test_project_apps import PROJECT, seed_project
from tests.unit.test_schedule_precheck_engine import _RoutedLoop
from tests.unit.test_workflow_deterministic_execution import _engine_runtime

pytestmark = pytest.mark.asyncio

ASSETS = Path(__file__).parents[2] / "cognis/system_skills/work-board"
SWEEP_NOW = json.loads((ASSETS / "board.rich.json").read_text())["actions"]["sweep_now"]
SEED = "seed_test"


class _SweepLoop(_RoutedLoop):
    """Route controller tools for real; the executor's program run returns no sources.

    The curate agent turn stages nothing, so curation keeps every item as swept.
    """

    def __init__(self) -> None:
        super().__init__()
        self.run_step = AsyncMock(return_value=StepOutput(summary="Curated", content="Curated"))

    async def execute_controller_tool(self, ctx, tool_call):
        if tool_call.name == "python_execute":
            self.contexts.append(ctx)
            return ToolResult(output=json.dumps({"result": {"sources": []}}), is_error=False)
        return await super().execute_controller_tool(ctx, tool_call)


def _board_config() -> dict[str, Any]:
    """One program source (any read-only tool); the program run itself is stubbed."""
    cfg = config()
    cfg["sources"] = [cfg["sources"][0]]
    cfg["sources"][0]["collect"]["ref"] = "builtin:artifact_get_metadata"
    cfg["working_hours"] = {"days": [1, 2, 3, 4, 5, 6, 7], "start": "00:00", "end": "23:59"}
    return cfg


async def _board(env) -> tuple[dict[str, str], Any]:
    await seed_project(env)
    service = await make_service(env)
    review = await plan(service, PROJECT, _board_config())
    applied = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
    assert applied.status == "applied", applied.model_dump_json()
    resources = await resources_of(env, applied.configuration_id)
    workflow = await WorkflowRegistry(env.factory).get(
        resources["sweep"], owner_email=OWNER, project_id=PROJECT
    )
    assert workflow is not None
    return resources, workflow


async def _engine(tmp_path: Path, env) -> tuple[Any, Any, _SweepLoop]:
    loop = _SweepLoop()
    db_engine, factory, engine, task, _ = await _engine_runtime(
        tmp_path, agent_loop=loop, database_engine=env.engine
    )
    service = RichDataService(factory, env.store, EvaluationRuntime())
    factory.configure(info={"rich_data_service": service})
    guardrails = engine._providers.guardrails
    guardrails.create_session = AsyncMock()
    guardrails.update_session_policy = AsyncMock()
    guardrails.update_session_status = AsyncMock()
    guardrails.report_reasoning = AsyncMock()
    evaluation = AsyncMock()
    evaluation.evaluate.return_value = EvaluationResult(decision="approve", call_id="eval_sql")
    loop.router = ToolRouter(
        guardrails=evaluation, artifact_store=env.store, session_factory=factory
    )
    manager = SessionManager(factory, engine._providers, SimpleNamespace(evict=AsyncMock()))
    manager.refresh_intaris_session_policy = AsyncMock(
        return_value={"evaluation_policy_version": "hybrid_v1"}
    )
    engine._session_manager = manager
    engine._providers._session_factory = factory
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=DATA_SQL_TOOL))
    registry.register(RegisteredTool(definition=PYTHON_EXECUTE_TOOL))
    registry.register(RegisteredTool(definition=ARTIFACT_GET_METADATA_TOOL))
    engine._resolve_step_runtime = AsyncMock(
        return_value=ResolvedStepRuntime(
            tool_registry=registry,
            executor_connection=None,
            cleanup=AsyncMock(),
            executor_environment=None,
        )
    )
    # The board's task: the board agent, for its owner, with the schedule's vars.
    async with factory() as db:
        await db.execute(
            sa.update(TaskRow)
            .where(TaskRow.task_id == task.task_id)
            .values(
                created_by=OWNER,
                agent_id=ATLAS,
                project_id=PROJECT,
                creation_origin="owner_configured",
            )
        )
        await db.commit()
    # Package schedules create their tasks with the owner's configured authority.
    task = task.model_copy(
        update={
            "created_by": OWNER,
            "agent_id": ATLAS,
            "project_id": PROJECT,
            "creation_origin": "owner_configured",
        }
    )
    return engine, task, loop


async def _stage_seed(env, ledger: str) -> None:
    """What the setup agent does: stage rows (JSON-typed, as from a JSON source), then sweep_now."""
    await sql(
        env,
        agent(),
        ledger,
        "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, title, status) "
        "SELECT to_json($seed), to_json('tracker'), to_json(k), 'tracker', to_json('pr'), to_json(t), to_json(s) "
        "FROM (VALUES ('tracker:a#1', 'Fix the export', 'changes_requested'), "
        "('tracker:a#2', 'Move tokens', 'waiting_review')) v(k, t, s)",
        seed=SEED,
    )
    step = SWEEP_NOW["workflow"]["steps"][0]["tool_call"]["args"]
    await sql(env, agent(), ledger, step["sql"], seed=SEED)


async def test_the_installed_sweep_runs_through_the_step_policy(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        resources, workflow = await _board(env)
        ledger = resources["ledger"]
        engine, task, _ = await _engine(tmp_path, env)
        await _stage_seed(env, ledger)

        async def fire(schedule: str, mode: str) -> Any:
            """One schedule run of the stored sweep, as the task queue starts it."""
            task_id = f"task_{mode}_board"
            async with env.factory() as db:
                await create_task(
                    db,
                    task_id=task_id,
                    created_by=OWNER,
                    agent_id=ATLAS,
                    title="Work board sweep",
                    status="running",
                    source_type="scheduler",
                    source_ref=resources[schedule],
                    workflow_id=workflow.workflow_id,
                    project_id=PROJECT,
                    creation_origin="owner_configured",
                    delivery_mode="preferred_channel",
                    allow_silent_completion=True,
                    workflow_state=WorkflowState().model_dump(mode="json"),
                )
                await db.commit()
            run = task.model_copy(
                update={
                    "task_id": task_id,
                    "source_ref": resources[schedule],
                    "workflow_id": workflow.workflow_id,
                    "result_data": {"vars": {"ledger": ledger, "mode": mode}},
                    "workflow_state": WorkflowState(),
                    "completion_delivery": CompletionDeliveryPolicy(allow_silent_completion=True),
                }
            )
            return await engine.execute_workflow(run, workflow)

        finished = await fire("schedule.delta", "delta")

        assert finished.status == TaskStatus.COMPLETED, finished.result_data
        outputs = finished.workflow_state.step_outputs
        assert outputs["plan"]["outputs"]["mode"] == "seed"
        # The collector program ran (on_error: continue would hide a refusal).
        assert outputs["collect"]["outputs"] == {"sources": []}, outputs["collect"]
        assert (outputs["merge"]["outputs"]["new"], outputs["merge"]["outputs"]["changed"]) == (
            2,
            0,
        )
        board = await sql(
            env, owner_actor(OWNER), ledger, "SELECT id AS key, lane FROM w.items ORDER BY id"
        )
        assert [(r["key"], r["lane"]) for r in board["rows"]] == [
            ("tracker:a#1", "needs_you"),
            ("tracker:a#2", "waiting"),
        ]

        # A full sweep plans, opens and merges too; nothing is staged, so nothing changes.
        full = await fire("schedule.full", "full")
        assert full.status == TaskStatus.COMPLETED, full.workflow_state.model_dump(
            mode="json", exclude={"effective_workflow_definition"}
        )
        steps = full.workflow_state.step_outputs
        assert steps["collect"]["outputs"] == {"sources": []}, steps["collect"]
        assert steps["merge"]["outputs"]["new"] == 0
        # A full sweep curates the open items; the agent staged nothing to judge.
        assert steps["curate_open"]["outputs"]["items"] == 2
        assert "curated" in steps
        curations = await sql(
            env, owner_actor(OWNER), ledger, "SELECT items, rejected FROM w.curations"
        )
        assert [(r["items"], r["rejected"]) for r in curations["rows"]] == [(0, 0)]


SWEEP = json.loads((ASSETS / "sweep.json").read_text())["steps"]
OPEN = next(s for s in SWEEP if s["name"] == "open")["tool_call"]["args"]["sql"]
MERGE = refreshing(json.loads((ASSETS / "merge.json").read_text()))
STAGE_ROW = (
    "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, title, status, "
    "last_verified_at) VALUES ($sweep, 'tracker', $key, 'tracker', 'pr', $title, $status, now())"
)


async def _quick_sweep(env, ledger: str, key: str, title: str, status: str) -> None:
    """A whole quick sweep of the other schedule: open, stage one row, merge, each committed."""
    sweep_id = f"sw_quick_{key[-1]}_{status}"
    await sql(
        env,
        agent(),
        ledger,
        OPEN,
        sweep=sweep_id,
        mode="delta",
        sources=json.dumps(["tracker"]),
        key=None,
        request=None,
        run="delta",
        reads="[]",
    )
    await sql(
        env,
        agent(),
        ledger,
        [STAGE_ROW, "INSERT INTO w.stage_status VALUES ($sweep, 'tracker', true, NULL)"],
        sweep=sweep_id,
        key=key,
        title=title,
        status=status,
    )
    await sql(env, agent(), ledger, MERGE, sweep=sweep_id)


async def test_a_full_sweep_merges_and_curates_while_quick_sweeps_commit(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        resources, workflow = await _board(env)
        ledger = resources["ledger"]
        engine, task, loop = await _engine(tmp_path, env)
        await _stage_seed(env, ledger)

        async def fire(schedule: str, mode: str) -> Any:
            """One schedule run of the stored sweep, as the task queue starts it."""
            task_id = f"task_{mode}_board"
            async with env.factory() as db:
                await create_task(
                    db,
                    task_id=task_id,
                    created_by=OWNER,
                    agent_id=ATLAS,
                    title="Work board sweep",
                    status="running",
                    source_type="scheduler",
                    source_ref=resources[schedule],
                    workflow_id=workflow.workflow_id,
                    project_id=PROJECT,
                    creation_origin="owner_configured",
                    delivery_mode="preferred_channel",
                    allow_silent_completion=True,
                    workflow_state=WorkflowState().model_dump(mode="json"),
                )
                await db.commit()
            run = task.model_copy(
                update={
                    "task_id": task_id,
                    "source_ref": resources[schedule],
                    "workflow_id": workflow.workflow_id,
                    "result_data": {"vars": {"ledger": ledger, "mode": mode}},
                    "workflow_state": WorkflowState(),
                    "completion_delivery": CompletionDeliveryPolicy(allow_silent_completion=True),
                }
            )
            return await engine.execute_workflow(run, workflow)

        assert (await fire("schedule.delta", "delta")).status == TaskStatus.COMPLETED

        # Two sweeps that staged rows and never merged: a full one that failed, and a
        # quick one opened before sweeps recorded their schedule.
        await sql(
            env,
            agent(),
            ledger,
            OPEN,
            sweep="sw_failed_full",
            mode="full",
            sources=json.dumps(["tracker"]),
            key=None,
            request=None,
            run="full",
            reads="[]",
        )
        await sql(
            env,
            agent(),
            ledger,
            [
                "INSERT INTO w.sweeps (sweep_id, mode, sources, item_key, started_at) "
                "VALUES ('sw_legacy_quick', 'delta', '[\"tracker\"]', NULL, now())",
                STAGE_ROW.replace("$sweep", "'sw_legacy_quick'"),
                STAGE_ROW.replace("$sweep", "'sw_failed_full'"),
            ],
            key="tracker:a#9",
            title="Never merged",
            status="waiting_review",
        )

        async def collect(ctx, tool_call):
            """The full sweep's collector reads the source in full: the items it has and
            one new item of its own sweep."""
            if tool_call.name != "python_execute":
                return await _RoutedLoop.execute_controller_tool(loop, ctx, tool_call)
            (sweep,) = (
                await sql(
                    env,
                    agent(),
                    ledger,
                    "SELECT sweep_id FROM w.sweeps WHERE finished_at IS NULL AND run = 'full'",
                )
            )["rows"]
            await sql(
                env,
                agent(),
                ledger,
                [
                    STAGE_ROW,
                    "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, title, "
                    "status, last_verified_at) SELECT $sweep, source, key, system, kind, title, "
                    "state, now() FROM w.links WHERE source = 'tracker'",
                    "INSERT INTO w.stage_status VALUES ($sweep, 'tracker', true, NULL)",
                ],
                sweep=sweep["sweep_id"],
                key="tracker:a#4",
                title="Full sweep found it",
                status="waiting_review",
            )
            return ToolResult(output=json.dumps({"result": {"sources": []}}), is_error=False)

        loop.execute_controller_tool = collect

        # A quick sweep commits while the full sweep's merge runs on the head it read.
        service = data_service(engine._providers._session_factory)
        real_job = service.sql_job
        raced: list[str] = []

        async def sql_job(sources, job, **kwargs):
            if job.get("commit") == "work board: merge" and not raced:
                raced.append("merge")
                await _quick_sweep(
                    env, ledger, "tracker:a#3", "Quick sweep found it", "waiting_review"
                )
            return await real_job(sources, job, **kwargs)

        service.sql_job = sql_job

        async def judge(*args: Any, **kwargs: Any) -> StepOutput:
            """The board agent judges both items; a quick sweep then changes one of them."""
            await sql(
                env,
                agent(),
                ledger,
                "INSERT INTO w.curation_stage (sweep_id, item_id, verdict, reason, why, next_step) "
                "SELECT sweep_id, k, 'actionable', 'requested_of_me', 'Asked you by name', 'Review it' "
                "FROM w.sweeps, (VALUES ('tracker:a#1'), ('tracker:a#2')) v(k) "
                "WHERE finished_at IS NOT NULL AND run = 'full' AND mode = 'full' "
                "AND sweep_id <> 'sw_failed_full'",
            )
            await _quick_sweep(env, ledger, "tracker:a#1", "Fix the export", "approved_green")
            return StepOutput(summary="Curated", content="Curated")

        loop.run_step = AsyncMock(side_effect=judge)

        finished = await fire("schedule.full", "full")

        assert raced == ["merge"]
        assert finished.status == TaskStatus.COMPLETED, finished.result_data
        assert finished.workflow_state.step_outputs["merge"]["outputs"]["new"] == 1

        async def rows(query: str) -> list[tuple[Any, ...]]:
            data = await sql(env, owner_actor(OWNER), ledger, query)
            return [tuple(r.values()) for r in data["rows"]]

        # Both sweeps' items are on the board; the never-merged rows are not.
        assert await rows("SELECT id FROM w.items ORDER BY id") == [
            ("tracker:a#1",),
            ("tracker:a#2",),
            ("tracker:a#3",),
            ("tracker:a#4",),
        ]
        # The judgement of the item that changed meanwhile is not applied.
        assert await rows("SELECT item_id, reason FROM w.curation ORDER BY item_id") == [
            ("tracker:a#2", "requested_of_me")
        ]
        assert await rows("SELECT count(*) FROM w.log WHERE kind = 'curation_stale'") == [(1,)]
        # The next sweep cleaned what the abandoned sweeps staged; nothing is left over.
        assert await rows("SELECT count(*) FROM w.stage_items") == [(0,)]
        assert await rows("SELECT count(*) FROM w.stage_status") == [(0,)]
        assert await rows("SELECT count(*) FROM w.curation_stage") == [(0,)]
        assert await rows("SELECT count(*) FROM w.sweeps WHERE finished_at IS NULL") == [(0,)]


async def test_the_quick_sweep_precheck_reads_the_ledger(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        resources, workflow = await _board(env)
        ledger = resources["ledger"]
        engine, task, _ = await _engine(tmp_path, env)
        fire = task.model_copy(
            update={
                "task_id": "task_sched_board",
                "workflow_id": workflow.workflow_id,
                "source_ref": resources["schedule.delta"],
                "creation_origin": "owner_configured",
                "completion_delivery": CompletionDeliveryPolicy(allow_silent_completion=True),
                "result_data": {"vars": {"ledger": ledger, "mode": "delta"}},
                "workflow_state": None,
            }
        )

        async def precheck() -> Any:
            return await engine.run_schedule_precheck(
                task=fire,
                workflow=workflow,
                trigger_context={
                    "type": "schedule",
                    "fire_id": "sfire_board",
                    "schedule_id": resources["schedule.delta"],
                    "scheduled_fire_at": "2026-12-03T12:00:00Z",
                    "timezone": "Europe/Prague",
                },
                fire_id="sfire_board",
                attempt=1,
                before_write=AsyncMock(),
            )

        async def sweeps() -> int:
            rows = await sql(env, owner_actor(OWNER), ledger, "SELECT count(*) AS n FROM w.sweeps")
            return rows["rows"][0]["n"]

        # The schedule names a profile the agent no longer has: the app goes on.
        fire = fire.model_copy(update={"agent_profile_id": "deleted"})
        # The program source is due; with no skill source due the whole sweep is
        # deterministic and finishes inside the precheck, without a task.
        assert await precheck() == PrecheckIdle("Sweep merged: 0 new, 0 changed, 0 retired.")
        assert await sweeps() == 1
        # Outside working hours nothing is due and nothing runs.
        await sql(
            env,
            owner_actor(OWNER),
            ledger,
            "UPDATE w.meta SET value = $hours WHERE key = 'hours'",
            hours=json.dumps({"days": [], "start": "00:00", "end": "23:59"}),
        )
        assert await precheck() == PrecheckIdle("No source is due.")
        assert await sweeps() == 1


async def test_a_source_nobody_could_read_for_an_hour_is_due_and_shown_until_it_is_read(
    tmp_path: Path,
) -> None:
    """The executor goes away in the middle of a sweep and stays away for an hour.

    Every quick sweep opens, cannot collect and never merges. That is no read: the source
    stays due, with a pause that outlasts the scheduler's own retry (30 seconds) and grows,
    and the board and the app's health say since when it is not read. Its items stay.
    """
    async with package_env(tmp_path) as env:
        resources, workflow = await _board(env)
        ledger = resources["ledger"]
        engine, task, loop = await _engine(tmp_path, env)
        fire = task.model_copy(
            update={
                "task_id": "task_sched_board",
                "workflow_id": workflow.workflow_id,
                "source_ref": resources["schedule.delta"],
                "creation_origin": "owner_configured",
                "completion_delivery": CompletionDeliveryPolicy(allow_silent_completion=True),
                "result_data": {"vars": {"ledger": ledger, "mode": "delta"}},
                "workflow_state": None,
            }
        )
        online = True
        collected = 0
        route = loop.execute_controller_tool

        async def execute(ctx: Any, tool_call: Any) -> Any:
            nonlocal collected
            if tool_call.name != "python_execute":
                return await route(ctx, tool_call)
            collected += 1
            if not online:
                raise TransientExecutorUnavailable("The executor is offline.", executor_id="laptop")
            await sql(
                env,
                agent(),
                ledger,
                "INSERT INTO w.stage_status SELECT sweep_id, 'tracker', true, NULL FROM w.sweeps "
                "WHERE finished_at IS NULL",
            )
            if collected == 1:
                await sql(
                    env,
                    agent(),
                    ledger,
                    "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, title, status, "
                    "last_verified_at) SELECT sweep_id, 'tracker', 'tracker:a#1', 'tracker', 'pr', "
                    "'Fix the export', 'changes_requested', now() FROM w.sweeps WHERE finished_at IS NULL",
                )
            else:
                await sql(
                    env,
                    agent(),
                    ledger,
                    "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, title, status, "
                    "last_verified_at) SELECT s.sweep_id, l.source, l.key, l.system, l.kind, l.title, "
                    "l.state, now() FROM w.links l, w.sweeps s WHERE s.finished_at IS NULL",
                )
            return ToolResult(output=json.dumps({"result": {"sources": []}}), is_error=False)

        loop.execute_controller_tool = execute

        async def check() -> bool:
            """One run of the quick sweep's schedule: whether it tried to read a source."""
            before = collected
            with suppress(PrecheckError) if not online else nullcontext():
                await engine.run_schedule_precheck(
                    task=fire,
                    workflow=workflow,
                    trigger_context={
                        "type": "schedule",
                        "fire_id": f"sfire_{collected}",
                        "schedule_id": resources["schedule.delta"],
                        "scheduled_fire_at": "2026-12-03T12:00:00Z",
                        "timezone": "Europe/Prague",
                    },
                    fire_id=f"sfire_{collected}",
                    attempt=1,
                    before_write=AsyncMock(),
                )
            return collected > before

        async def pass_five_minutes() -> None:
            await sql(
                env,
                agent(),
                ledger,
                [
                    "UPDATE w.sweeps SET started_at = started_at - INTERVAL 5 MINUTE, "
                    "finished_at = finished_at - INTERVAL 5 MINUTE",
                    "UPDATE w.source_added SET added_at = added_at - INTERVAL 5 MINUTE",
                ],
            )

        service = await make_service(env)
        async with env.factory() as db:
            configuration = await db.scalar(
                sa.select(PackageLedgerRow.configuration_id).where(
                    PackageLedgerRow.resource_id == ledger
                )
            )

        async def shown() -> tuple[bool, list[tuple[str, str]]]:
            """Whether the board marks the source as not read, and the app's health issues."""
            row = await sql(
                env,
                owner_actor(OWNER),
                ledger,
                "SELECT gap_since IS NOT NULL AS unread FROM w.source_health",
            )
            detail = await service.get_configuration(OWNER, configuration)
            (listed,) = await service.list_configurations(OWNER)
            assert listed.health_status == detail.health.status
            return row["rows"][0]["unread"], [
                (issue.severity, issue.code) for issue in detail.health.issues
            ]

        assert await check()
        assert await shown() == (False, [])

        online = False
        tried: list[int] = []
        for minute in range(5, 65, 5):
            await pass_five_minutes()
            if await check():
                tried.append(minute)
                assert not await check(), "the scheduler's quick retry must find nothing due"
            if minute == 30:
                # Two runs that could not read it are no reason to worry anyone.
                assert await shown() == (False, [])
        # Its 15-minute cadence, then again at the next run, then ever less often.
        assert tried == [15, 20, 30, 45, 60]
        assert await shown() == (True, [("warning", "data_stale")])
        # The app says so where someone looks at it; nobody gets a notice.
        async with env.factory() as db:
            assert await _app_issues(db, OWNER, None) == ([], False)
        # Whoever may no longer read the data does not learn it from the app's health either.
        async with env.factory() as db:
            db.add(User(email="other@example.com", role="user", is_active=True))
            await db.flush()
            theirs = await create_project(db, owner_email="other@example.com", name="Theirs")
            data = sa.update(ArtifactRecordRow).where(ArtifactRecordRow.lineage_id == ledger)
            before = await db.scalar(
                sa.select(ArtifactRecordRow.project_id).where(
                    ArtifactRecordRow.lineage_id == ledger
                )
            )
            await db.execute(data.values(project_id=theirs.project_id))
            await db.commit()
        detail = await service.get_configuration(OWNER, configuration)
        assert "data_stale" not in [issue.code for issue in detail.health.issues]
        async with env.factory() as db:
            await db.execute(data.values(project_id=before))
            await db.commit()
        items = "SELECT id, lane FROM w.items"
        assert (await sql(env, agent(), ledger, items))["rows"] == [
            {"id": "tracker:a#1", "lane": "needs_you"}
        ]
        closed = "SELECT count(*) AS n FROM w.log WHERE kind = 'retired'"
        assert (await sql(env, agent(), ledger, closed))["rows"] == [{"n": 0}]

        # It is back: the next run that is due reads it, and nothing is left to say.
        online = True
        for _ in range(3):
            await pass_five_minutes()
            if await check():
                break
        assert await shown() == (False, [])
        assert (await sql(env, agent(), ledger, items))["rows"] == [
            {"id": "tracker:a#1", "lane": "needs_you"}
        ]


async def test_a_model_that_is_away_for_hours_never_holds_up_the_program_sources(
    tmp_path: Path,
) -> None:
    """Every model refuses until its limit resets in five hours. The quick sweep goes on
    without the skill source, tries it again after its pause and reads it once it can."""
    async with package_env(tmp_path) as env:
        await seed_project(env)
        cfg = config()
        cfg["sources"][0]["collect"]["ref"] = "builtin:artifact_get_metadata"
        cfg["sources"][0]["delta_minutes"] = 5
        cfg["working_hours"] = {"days": [1, 2, 3, 4, 5, 6, 7], "start": "00:00", "end": "23:59"}
        service = await make_service(env)
        review = await plan(service, PROJECT, cfg)
        applied = await service.apply_plan(OWNER, review.plan_id, review.plan_hash)
        assert applied.status == "applied", applied.model_dump_json()
        resources = await resources_of(env, applied.configuration_id)
        ledger = resources["ledger"]
        workflow = await WorkflowRegistry(env.factory).get(
            resources["sweep"], owner_email=OWNER, project_id=PROJECT
        )
        engine, task, loop = await _engine(tmp_path, env)
        route = loop.execute_controller_tool
        read = (
            "INSERT INTO w.stage_status SELECT sweep_id, $source, true, NULL FROM w.sweeps "
            "WHERE finished_at IS NULL"
        )

        async def collect(ctx: Any, tool_call: Any) -> Any:
            if tool_call.name != "python_execute":
                return await route(ctx, tool_call)
            await sql(env, agent(), ledger, read, source="tracker")
            return ToolResult(output=json.dumps({"result": {"sources": []}}), is_error=False)

        loop.execute_controller_tool = collect
        limit = "All accounts reached their limit; it resets in 5 hours."
        away = StepOutput(
            summary=limit,
            error=limit,
            metadata={"model_error": {"transient": True, "retry_after_seconds": 18000}},
        )
        loop.run_step = AsyncMock(return_value=away)

        async def quick_sweep(minute: int, then: int) -> tuple[Any, list[str]]:
            """One run of the quick schedule, and the minutes after it: its status and
            the sources it read."""
            task_id = f"task_quick_{minute}"
            async with env.factory() as db:
                await create_task(
                    db,
                    task_id=task_id,
                    created_by=OWNER,
                    agent_id=ATLAS,
                    title="Work board sweep",
                    status="running",
                    source_type="scheduler",
                    source_ref=resources["schedule.delta"],
                    workflow_id=workflow.workflow_id,
                    project_id=PROJECT,
                    creation_origin="owner_configured",
                    allow_silent_completion=True,
                    workflow_state=WorkflowState().model_dump(mode="json"),
                )
                await db.commit()
            run = task.model_copy(
                update={
                    "task_id": task_id,
                    "source_ref": resources["schedule.delta"],
                    "workflow_id": workflow.workflow_id,
                    "result_data": {"vars": {"ledger": ledger, "mode": "delta"}},
                    "workflow_state": WorkflowState(),
                    "completion_delivery": CompletionDeliveryPolicy(allow_silent_completion=True),
                }
            )
            status = (await engine.execute_workflow(run, workflow)).status
            sweeps = await sql(
                env,
                agent(),
                ledger,
                "SELECT CAST(coverage AS VARCHAR) AS coverage FROM w.sweeps "
                "WHERE finished_at IS NOT NULL ORDER BY started_at DESC LIMIT 1",
            )
            await sql(
                env,
                agent(),
                ledger,
                [
                    f"UPDATE w.sweeps SET started_at = started_at - INTERVAL {then} MINUTE, "
                    f"finished_at = finished_at - INTERVAL {then} MINUTE",
                    f"UPDATE w.source_added SET added_at = added_at - INTERVAL {then} MINUTE",
                ],
            )
            return status, json.loads(sweeps["rows"][0]["coverage"]) if sweeps["rows"] else []

        tried = []
        for minute, then in ((0, 5), (5, 25), (30, 5), (35, 25)):
            before = loop.run_step.await_count
            assert await quick_sweep(minute, then) == (TaskStatus.COMPLETED, ["tracker"]), minute
            if loop.run_step.await_count > before:
                tried.append(minute)
        assert tried == [0, 30]

        async def read_mail(*args: Any, **kwargs: Any) -> StepOutput:
            await sql(env, agent(), ledger, read, source="mail")
            return StepOutput(summary="Read", content="Read")

        loop.run_step = AsyncMock(side_effect=read_mail)
        status, sources = await quick_sweep(60, 5)
        assert (status, sorted(sources)) == (TaskStatus.COMPLETED, ["mail", "tracker"])
        assert loop.run_step.await_count == 1


async def _scheduled(
    engine: Any,
    env: Any,
    task: Any,
    resources: dict[str, str],
    workflow: Any,
    mode: str,
    state: WorkflowState | None = None,
) -> Any:
    """One scheduled run of the stored sweep, as the task queue starts it.

    ``state`` is what the schedule's precheck handed over, if it found work.
    """
    state = state or WorkflowState()
    task_id = f"task_{mode}_contended"
    source_ref = resources[f"schedule.{mode}"]
    async with env.factory() as db:
        await create_task(
            db,
            task_id=task_id,
            created_by=OWNER,
            agent_id=ATLAS,
            title="Work board sweep",
            status="running",
            source_type="scheduler",
            source_ref=source_ref,
            workflow_id=workflow.workflow_id,
            project_id=PROJECT,
            creation_origin="owner_configured",
            allow_silent_completion=True,
            workflow_state=state.model_dump(mode="json"),
        )
        await db.commit()
    run = task.model_copy(
        update={
            "task_id": task_id,
            "source_ref": source_ref,
            "workflow_id": workflow.workflow_id,
            "result_data": {"vars": {"ledger": resources["ledger"], "mode": mode}},
            "workflow_state": state,
            "completion_delivery": CompletionDeliveryPolicy(allow_silent_completion=True),
        }
    )
    return await engine.execute_workflow(run, workflow)


async def test_a_full_sweep_lands_every_paid_result_when_other_saves_get_in_first(
    tmp_path: Path,
) -> None:
    """Another writer commits during both attempts of each save's first try."""
    async with package_env(tmp_path) as env:
        resources, workflow = await _board(env)
        ledger = resources["ledger"]
        engine, task, loop = await _engine(tmp_path, env)
        route = loop.execute_controller_tool
        full = "FROM w.sweeps WHERE run = 'full'"

        async def tools(ctx: Any, tool_call: Any) -> Any:
            if tool_call.name == "python_execute":
                await sql(
                    env,
                    agent(),
                    ledger,
                    [
                        "INSERT INTO w.stage_items (sweep_id, source, key, system, kind, title, "
                        "status, thread, last_verified_at) SELECT sweep_id, 'tracker', "
                        f"'tracker:a#1', 'tracker', 'pr', 'Fix it', 'waiting_review', 't1', now() {full}",
                        f"INSERT INTO w.stage_status SELECT sweep_id, 'tracker', true, NULL {full}",
                    ],
                )
            elif tool_call.arguments.get("commit") == "work board: recap input":
                # A due recap, without a day of facts to write it from.
                row = {"due": 1, "language": "en", "periods": "[]", "gaps": "[]"}
                return ToolResult(output=json.dumps({"rows": [row]}), is_error=False)
            return await route(ctx, tool_call)

        loop.execute_controller_tool = tools

        async def work(*args: Any, **kwargs: Any) -> StepOutput:
            """The paid turns: the one that judges finds the item in the curation input."""
            await sql(
                env,
                agent(),
                ledger,
                "INSERT INTO w.curation_stage (sweep_id, item_id, verdict, reason, why, next_step) "
                "SELECT sweep_id, item_id, 'actionable', 'requested_of_me', 'Asked you', 'Review it' "
                "FROM w.curation_seen WHERE NOT EXISTS (SELECT 1 FROM w.curations)",
            )
            return StepOutput(summary="Done", content="Done")

        loop.run_step = AsyncMock(side_effect=work)
        attempts = dict.fromkeys(
            (
                "work board: merge",
                "work board: settle proposal",
                "work board: curation input",
                "work board: curation",
                "work board: record what was done",
                "work board: recaps",
            ),
            0,
        )
        service = data_service(engine._providers._session_factory)
        real_job = service.sql_job

        async def sql_job(sources: Any, job: Any, **kwargs: Any) -> Any:
            save = job.get("commit")
            if save in attempts:
                attempts[save] += 1
                if attempts[save] <= 2:
                    await sql(env, agent(), ledger, "UPDATE w.meta SET value = value")
            return await real_job(sources, job, **kwargs)

        service.sql_job = sql_job

        finished = await _scheduled(engine, env, task, resources, workflow, "full")

        assert finished.status == TaskStatus.COMPLETED, finished.result_summary
        assert finished.result_summary == "Sweep merged: 1 new, 0 changed, 0 retired."
        assert attempts == dict.fromkeys(attempts, 3)
        # No paid turn ran twice: links, judgement and recap, one each.
        assert loop.run_step.await_count == 3
        judged = await sql(
            env, owner_actor(OWNER), ledger, "SELECT item_id, reason, why FROM w.curation"
        )
        assert [tuple(row.values()) for row in judged["rows"]] == [
            ("tracker:a#1", "requested_of_me", "Asked you")
        ]


@pytest.mark.parametrize(("code", "tries"), [("conflict", 11), ("sql_failed", 1)])
async def test_a_save_that_never_lands_fails_the_sweep_and_only_a_conflict_is_tried_again(
    tmp_path: Path, code: str, tries: int
) -> None:
    async with package_env(tmp_path) as env:
        resources, workflow = await _board(env)
        engine, task, loop = await _engine(tmp_path, env)
        route = loop.execute_controller_tool
        calls: list[str] = []

        async def tools(ctx: Any, tool_call: Any) -> Any:
            if tool_call.arguments.get("commit") != "work board: merge":
                return await route(ctx, tool_call)
            calls.append(tool_call.call_id)
            # Text that only mentions a conflict is not one.
            return sql_error(code, message='Not the {"code": "conflict"} you look for')

        loop.execute_controller_tool = tools

        # The quick sweep's precheck hands a save that lost to another one over to
        # its task, and still reads any other failed save as a failed check.
        fire = task.model_copy(
            update={
                "task_id": "task_sched_board",
                "workflow_id": workflow.workflow_id,
                "source_ref": resources["schedule.delta"],
                "completion_delivery": CompletionDeliveryPolicy(allow_silent_completion=True),
                "result_data": {"vars": {"ledger": resources["ledger"], "mode": "delta"}},
                "workflow_state": None,
            }
        )
        precheck = engine.run_schedule_precheck(
            task=fire,
            workflow=workflow,
            trigger_context={
                "type": "schedule",
                "fire_id": "sfire_board",
                "schedule_id": resources["schedule.delta"],
                "scheduled_fire_at": "2026-12-03T12:00:00Z",
                "timezone": "UTC",
            },
            fire_id="sfire_board",
            attempt=1,
            before_write=AsyncMock(),
        )
        if code == "conflict":
            handed_over = await precheck
            assert isinstance(handed_over, PrecheckWork)
            state = handed_over.workflow_state
            assert workflow.steps[state.current_step_index].name == "merge"
            assert "merge" not in state.step_outputs
        else:
            with pytest.raises(PrecheckError, match="Step 'merge' failed"):
                await precheck
        assert len(calls) == 1

        calls.clear()
        finished = await _scheduled(engine, env, task, resources, workflow, "full")

        assert finished.status == TaskStatus.FAILED
        assert finished.result_summary == "The sweep could not save its merge."
        # Every try is a new call, not the recorded result of the one before.
        assert (len(calls), len(set(calls))) == (tries, tries)
        loop.run_step.assert_not_awaited()


async def test_a_quick_check_whose_refresh_loses_to_another_save_hands_it_to_its_task(
    tmp_path: Path,
) -> None:
    """Another writer commits during both attempts of the check's refresh."""
    async with package_env(tmp_path) as env:
        resources, workflow = await _board(env)
        ledger = resources["ledger"]
        engine, task, loop = await _engine(tmp_path, env)
        fire = task.model_copy(
            update={
                "task_id": "task_sched_board",
                "workflow_id": workflow.workflow_id,
                "source_ref": resources["schedule.delta"],
                "completion_delivery": CompletionDeliveryPolicy(allow_silent_completion=True),
                "result_data": {"vars": {"ledger": ledger, "mode": "delta"}},
                "workflow_state": None,
            }
        )

        async def precheck(fire_id: str) -> Any:
            return await engine.run_schedule_precheck(
                task=fire,
                workflow=workflow,
                trigger_context={
                    "type": "schedule",
                    "fire_id": fire_id,
                    "schedule_id": resources["schedule.delta"],
                    "scheduled_fire_at": "2026-12-03T12:00:00Z",
                    "timezone": "UTC",
                },
                fire_id=fire_id,
                attempt=1,
                before_write=AsyncMock(),
            )

        # A first check reads the due program source; after it, and outside working
        # hours, nothing is due and only the stored focus needs its refresh.
        assert await precheck("sfire_first") == PrecheckIdle(
            "Sweep merged: 0 new, 0 changed, 0 retired."
        )
        await sql(
            env,
            owner_actor(OWNER),
            ledger,
            "UPDATE w.meta SET value = $hours WHERE key = 'hours'",
            hours=json.dumps({"days": [], "start": "00:00", "end": "23:59"}),
        )
        await sql(
            env,
            agent(),
            ledger,
            "UPDATE w.focus_state SET refreshed_at = now() - INTERVAL 2 HOUR",
        )
        focus = "SELECT CAST(refreshed_at AS VARCHAR) AS at FROM w.focus_state"
        stale = (await sql(env, owner_actor(OWNER), ledger, focus))["rows"]
        refreshes = 0
        service = data_service(engine._providers._session_factory)
        real_job = service.sql_job

        async def sql_job(sources: Any, job: Any, **kwargs: Any) -> Any:
            nonlocal refreshes
            if job.get("commit") == "work board: refresh focus":
                refreshes += 1
                if refreshes <= 2:
                    await sql(env, agent(), ledger, "UPDATE w.meta SET value = value")
            return await real_job(sources, job, **kwargs)

        service.sql_job = sql_job

        outcome = await precheck("sfire_board")

        # Not a failed check: work for a task, which starts at the refresh.
        assert isinstance(outcome, PrecheckWork)
        state = outcome.workflow_state
        assert workflow.steps[state.current_step_index].name == "refresh"
        assert refreshes == 2
        assert (await sql(env, owner_actor(OWNER), ledger, focus))["rows"] == stale

        finished = await _scheduled(engine, env, task, resources, workflow, "delta", state)

        # The task refreshes again with a new call and ends as a check with nothing due does.
        assert finished.status == TaskStatus.COMPLETED, finished.result_summary
        ran = finished.workflow_state.step_outputs
        assert "refresh" in ran
        assert ran["idle"]["summary"] == "No source is due."
        assert "open" not in ran
        assert refreshes == 3
        refreshed = (await sql(env, owner_actor(OWNER), ledger, focus))["rows"]
        assert len(refreshed) == 1
        assert refreshed != stale
        loop.run_step.assert_not_awaited()
