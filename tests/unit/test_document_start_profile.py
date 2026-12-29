"""Work started from a document follows its agent's startup setting, as a new chat does."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cognis.core.workflow_engine import WorkflowEngine
from cognis.models.task import TaskModel
from cognis.models.workflow import PinnedPackageRelease, StepOutput, Workflow, WorkflowState
from cognis.store.models import Agent, Base, Conversation, Session, Task
from tests.unit.test_agent_loop import _step_complete_test_loop
from tests.unit.test_routed_output_engine import EventGuardrails

pytestmark = pytest.mark.asyncio

OWNER = "alice@example.com"
RELEASE = PinnedPackageRelease(configuration_id="pcfg_1", package_id="example.app", version="1.0.0")


def _answer(profile: str) -> dict[str, Any]:
    return {
        "model": "test/classifier",
        "answers": {
            "profile": {
                "type": "choice",
                "choice": f"select:{profile}",
                "confidence": 0.95,
                "probabilities": {
                    "keep_default": 0.03,
                    **{f"select:{name}": 0.02 for name in ("deep", "light")},
                    f"select:{profile}": 0.95,
                },
            }
        },
    }


async def _run(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    source_type: str | None,
    auto: bool = True,
    task_profile: str | None = None,
    step_profile: str | None = None,
    release: PinnedPackageRelease | None = None,
) -> tuple[list[str | None], AsyncMock, Any]:
    """Run a two-step task; the profile each step ran with, and the classifier."""
    database = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'tasks.db'}")
    try:
        async with database.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(database, expire_on_commit=False)
        shared_step = {
            "type": "run",
            "require_deliverable": False,
            "completion": {"evaluate": False, "max_attempts": 1, "on_exhausted": "fail"},
        }
        workflow = Workflow.model_validate(
            {
                "workflow_id": "wf_example",
                "name": "Example",
                "interaction": {"mode": "none"},
                "steps": [
                    {
                        "name": "first",
                        **shared_step,
                        "prompt": "Find the root cause.",
                        "agent_profile_id": step_profile,
                    },
                    {
                        "name": "second",
                        **shared_step,
                        "prompt": "Fix it.",
                    },
                ],
            }
        )
        task = TaskModel(
            task_id="task_example",
            title="Example",
            created_by=OWNER,
            agent_id="engineer",
            agent_profile_id=task_profile,
            workflow_id=workflow.workflow_id,
            source_type=source_type,
            status="running",
            workflow_state=WorkflowState(package_release=release),
        )
        async with factory() as db:
            db.add(
                Agent(
                    agent_id="engineer",
                    owner_email=OWNER,
                    name="Engineer",
                    agent_type="primary",
                    status="active",
                    default_agent_profile_id="routine",
                    execution={"auto_profile_selection": {"enabled": auto}},
                    agent_profiles={
                        name: {"description": f"{name} work.", "agent_switchable": True}
                        for name in ("routine", "deep", "light")
                    },
                )
            )
            db.add(
                Task(
                    task_id=task.task_id,
                    title=task.title,
                    created_by=OWNER,
                    agent_id="engineer",
                    workflow_id=workflow.workflow_id,
                    source_type=source_type,
                    status="running",
                )
            )
            await db.commit()

        classify = AsyncMock(return_value=_answer("deep"))
        loop = _step_complete_test_loop(SimpleNamespace(classify=classify))
        loop._session_factory = factory
        loop.providers.guardrails = EventGuardrails()
        loop.session_cache.get_entry = lambda _session_id: None
        ran: list[str | None] = []

        async def create_session(**kwargs: Any) -> tuple[Any, Any]:
            number = len(ran)
            ids = f"conv_{number}", f"sess_{number}"
            async with factory() as db:
                db.add(
                    Conversation(
                        conversation_id=ids[0],
                        user_email=OWNER,
                        agent_id="engineer",
                        context_type="task",
                        context_ref=task.task_id,
                    )
                )
                db.add(
                    Session(
                        session_id=ids[1],
                        conversation_id=ids[0],
                        user_email=OWNER,
                        agent_id="engineer",
                        activity_scope_id=ids[1],
                    )
                )
                await db.commit()
            shared = {"conversation_id": ids[0], "user_email": OWNER, "agent_id": "engineer"}
            return (
                SimpleNamespace(**shared, title=None, title_source="unset"),
                SimpleNamespace(
                    **shared,
                    session_id=ids[1],
                    intaris_session_id=ids[1],
                    parent_session_id=None,
                    delegation_mode="primary",
                    status="active",
                ),
            )

        async def run_step(ctx: Any, **_kwargs: Any) -> StepOutput:
            ran.append(ctx.runtime_info["resolved_agent_profile_id"])
            return StepOutput(summary="Done", content="Done")

        loop.session_manager.session_factory = factory
        loop.session_manager.create_conversation_with_root_session = create_session
        loop.session_manager.refresh_intaris_session_policy = AsyncMock()
        loop.run_step = run_step

        async def runtime_factory(**_kwargs: Any) -> Any:
            return SimpleNamespace(
                tool_registry=None,
                rebuild_tool_registry=None,
                refresh_executor_pool=None,
                executor_connection=None,
                executor_environment=None,
                runtime_info={},
                cleanup=lambda: asyncio.sleep(0),
            )

        engine = WorkflowEngine(
            session_factory=factory,
            providers=loop.providers,
            agent_loop=loop,
            step_evaluator=SimpleNamespace(),
            workflow_registry=SimpleNamespace(),
            session_manager=loop.session_manager,
            event_bus=loop.event_bus,
            pause_waiter=loop.pause_waiter,
            session_cache=loop.session_cache,
            step_runtime_factory=runtime_factory,
        )
        # Where the outcome is told is not under test.
        monkeypatch.setattr(engine, "_deliver_task_result", AsyncMock())
        result = await asyncio.wait_for(engine.execute_workflow(task, workflow), timeout=30)
        return ran, classify, result
    finally:
        await database.dispose()


@pytest.mark.parametrize("source_type", ["deliverable_action", "deliverable_work"])
async def test_auto_chooses_once_for_a_task_a_document_started(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, source_type: str
) -> None:
    ran, classify, result = await _run(tmp_path, monkeypatch, source_type=source_type)
    assert result.status == "completed"
    assert ran == ["deep", "deep"]
    assert classify.await_count == 1


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({"source_type": "deliverable_action", "auto": False}, ["routine", "routine"]),
        ({"source_type": "scheduler"}, ["routine", "routine"]),
        ({"source_type": "deliverable_work", "task_profile": "light"}, ["light", "light"]),
    ],
)
async def test_nothing_is_classified_without_auto_or_with_a_chosen_profile(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, options: dict[str, Any], expected: list[str]
) -> None:
    ran, classify, _ = await _run(tmp_path, monkeypatch, **options)
    assert ran == expected
    classify.assert_not_awaited()


async def test_a_step_that_names_its_profile_keeps_it(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran, _, _ = await _run(
        tmp_path, monkeypatch, source_type="deliverable_action", step_profile="light"
    )
    assert ran == ["light", "deep"]


async def test_an_app_goes_on_when_its_profile_is_gone(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran, _, result = await _run(
        tmp_path,
        monkeypatch,
        source_type="scheduler",
        task_profile="deleted",
        step_profile="deleted",
        release=RELEASE,
    )
    assert result.status == "completed"
    assert ran == ["routine", "routine"]


async def test_a_person_s_own_choice_that_is_gone_still_fails(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran, _, result = await _run(
        tmp_path, monkeypatch, source_type="scheduler", task_profile="deleted"
    )
    assert (result.status, ran) == ("failed", [])
