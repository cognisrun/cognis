"""Agents manage packages for their chat's user, as they manage schedules."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackagePlanRequest
from cognis.api.runtime_support import select_static_tools, static_tool_definitions
from cognis.core.packages.manifest import BUNDLED_ROOT, MANIFEST_FILENAME
from cognis.core.packages.tool_handler import build_package_tool_handlers
from cognis.core.scheduler import Scheduler
from cognis.core.step_profiles import resolve_step_profile, step_profile_allows_tool
from cognis.core.tool_router import PERSON_APPROVED
from cognis.models.agent import AgentDefinition
from cognis.models.tool import native_tool_classification_error
from cognis.models.workflow import StepDefinition
from cognis.providers.memory.backends import MemoryBackends
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.models import (
    Agent,
    PackageConfigurationRow,
    PackagePlanRow,
    Schedule,
    WorkflowRow,
)
from cognis.tools import classification
from tests.unit.journal_package_fixtures import build_legacy_journal
from tests.unit.package_env import (
    ATLAS,
    BROOK,
    OTHER,
    OWNER,
    VIEWER,
    as_before_apps_owned_their_resources,
    package_env,
)
from tests.unit.test_journal_package import NEW_CONFIG, ledger_of, make_service, snapshot

PACKAGE_TOOLS = {
    "package_list",
    "package_get",
    "package_plan",
    "package_apply",
    "package_discard",
    "package_status",
    "package_publish",
    "package_export",
    "package_install",
    "package_update",
    "package_uninstall",
    "package_make_app",
    "package_release",
}
OWNER_CHAT = SimpleNamespace(runtime_metadata={"agent_creation_origin": "owner_delegated"})
TASK_STEP = SimpleNamespace(runtime_metadata={"agent_creation_origin": "agent_composed"})
# The same calls after a person approved them for the agent the tools act as (the
# router names it). An agent setting up the Journal turns its capture hook on for the
# other handlers too, which needs that (plan_changes_agents).
APPROVED_OWNER_CHAT = SimpleNamespace(
    runtime_metadata={**OWNER_CHAT.runtime_metadata, PERSON_APPROVED: ATLAS}
)
APPROVED_TASK_STEP = SimpleNamespace(
    runtime_metadata={**TASK_STEP.runtime_metadata, PERSON_APPROVED: ATLAS}
)


def tools_for(service: Any, user: str = OWNER, agent: str = ATLAS) -> dict[str, Any]:
    """The package tools of an agent in a chat of ``user``, on the configured service."""
    owner = OTHER if agent == "ember" else OWNER
    access = RuntimeAccessContext(user_email=user, agent_id=agent, agent_owner_email=owner)
    return build_package_tool_handlers(lambda: service, access)


async def schedules(env: Any) -> list[Schedule]:
    async with env.factory() as db:
        return list(await db.scalars(sa.select(Schedule)))


def test_package_tools_reach_primary_agents() -> None:
    definitions = {tool.name: tool for tool in static_tool_definitions()}
    assert set(definitions) >= PACKAGE_TOOLS
    for name in PACKAGE_TOOLS:
        assert native_tool_classification_error(definitions[name]) is None, name
    assert definitions["package_list"].read_only and definitions["package_get"].read_only
    for name in ("package_plan", "package_apply", "package_discard"):
        assert not definitions[name].read_only, name
    assert definitions["package_apply"].non_bypassable

    agent = AgentDefinition.model_validate(
        {"agent_id": ATLAS, "owner_email": OWNER, "name": "Atlas"}
    )
    access = RuntimeAccessContext(user_email=OWNER, agent_id=ATLAS, agent_owner_email=OWNER)
    selected = {
        tool.name
        for tool in select_static_tools(agent, memory_installed=frozenset(), access_context=access)
    }
    assert selected >= PACKAGE_TOOLS
    # A primary chat's profile keeps them (discoverable through search_tools).
    profile = resolve_step_profile(
        StepDefinition(name="chat", type="run", step_profile_id="system:direct-default")
    )
    for tool in classification.classify_tool_definitions_sync(
        [definitions[name] for name in sorted(PACKAGE_TOOLS)]
    ):
        assert step_profile_allows_tool(tool, profile), tool.name


@pytest.mark.asyncio
async def test_the_packages_skill_makes_the_search_only_package_tools_available(
    tmp_path: Path,
) -> None:
    from cognis.bootstrap import seed_builtin_management_skills
    from cognis.core.step_profiles import SEED_DEFAULT_DEFERRED
    from cognis.models.tool import stable_tool_id
    from cognis.store.queries import get_skill_scoped
    from cognis.tools.builtin.skill_management import handle_skill_management_tool

    definitions = {tool.name: tool for tool in static_tool_definitions()}
    package_tool_ids = {stable_tool_id(definitions[name]) for name in PACKAGE_TOOLS}
    # No chat or task step carries them directly.
    assert set(SEED_DEFAULT_DEFERRED) >= PACKAGE_TOOLS
    async with package_env(tmp_path) as env:
        async with env.factory() as db:
            await seed_builtin_management_skills(db)
            await db.commit()
            skill = await get_skill_scoped(db, "cognis-packages", owner_email=OWNER)
        assert skill is not None and skill.is_system and not skill.auto_load
        assert set(skill.linked_tool_ids or []) == package_tool_ids

        loaded = await handle_skill_management_tool(
            "skill_load",
            {"skill_id": "cognis-packages"},
            env.factory,
            OWNER,
            artifact_store=env.store,
        )

        assert not loaded.is_error, loaded.output
        assert set(loaded.metadata["discovered_tool_ids"]) == package_tool_ids


@pytest.mark.asyncio
async def test_tools_act_for_the_runtime_user(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        handlers = tools_for(service, agent=BROOK)

        listed = await handlers["package_list"]({}, None)
        # Every app that comes with Cognis, as its own manifest names it, in id order.
        bundled = sorted(
            json.loads(path.read_text())["id"]
            for path in BUNDLED_ROOT.glob(f"*/{MANIFEST_FILENAME}")
        )
        assert {"cognis.journal", "cognis.github", "cognis.linear"} <= set(bundled)
        assert [item["id"] for item in listed["packages"]] == bundled
        detail = await handlers["package_get"]({"package_id": "cognis.journal"}, None)
        assert "collector" in detail["config_schema"]["properties"]
        assert detail["agent_brief"].startswith("# Setting up the Journal")
        invalid = await handlers["package_plan"](
            {"package_id": "cognis.journal", "action": "configure", "config": {"handlers": []}},
            None,
        )
        assert invalid["error"] == "invalid_config"
        assert {item["path"] for item in invalid["details"]["errors"]} >= {
            "/collector",
            "/handlers",
        }

        planned = await handlers["package_plan"](
            {"package_id": "cognis.journal", "action": "configure", "config": NEW_CONFIG}, None
        )

        assert planned["status"] == "pending" and planned["plan_id"].startswith("pplan_")
        assert len(planned["plan_hash"]) == 64
        assert {op["action"] for op in planned["operations"]} == {"create"}
        assert all("payload" not in op for op in planned["operations"])
        async with env.factory() as db:
            row = await db.get(PackagePlanRow, planned["plan_id"])
            assert row is not None
            assert (row.owner_email, row.created_by_agent_id) == (OWNER, BROOK)
            assert await db.scalar(sa.select(sa.func.count()).select_from(Schedule)) == 0

        # Another person's agent sees none of it and cannot plan with the owner's agents.
        stranger = tools_for(service, user=OTHER, agent="ember")
        assert (await stranger["package_list"]({}, None))["configurations"] == []
        refused = await stranger["package_plan"](
            {"package_id": "cognis.journal", "action": "configure", "config": NEW_CONFIG}, None
        )
        assert refused["error"] == "invalid_config"
        assert "/collector/agent_id" in {item["path"] for item in refused["details"]["errors"]}


@pytest.mark.asyncio
async def test_an_agent_in_the_owners_chat_sets_up_a_journal_with_the_owners_approval(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        planner, applier = tools_for(service, agent=BROOK), tools_for(service, agent=ATLAS)
        planned = await planner["package_plan"](
            {"package_id": "cognis.journal", "action": "configure", "config": NEW_CONFIG},
            OWNER_CHAT,
        )

        # Another agent of the owner applies the plan the first one computed.
        result = await applier["package_apply"](
            {"plan_id": planned["plan_id"], "plan_hash": planned["plan_hash"]},
            APPROVED_OWNER_CHAT,
        )

        assert (result["status"], result["applied_by_agent_id"]) == ("applied", ATLAS)
        assert result["summary"].startswith("Applied: ") and "create" in result["summary"]
        rows = await schedules(env)
        assert rows and {(row.creation_origin, row.configured_by_agent_id) for row in rows} == {
            ("owner_delegated", ATLAS)
        }
        assert all(Scheduler._precheck_bypass_reason(row) is None for row in rows if row.precheck)
        ledger = await ledger_of(env, result["configuration_id"])
        assert {ledger[key] for key in ledger if key.startswith("schedule.")} == {
            row.schedule_id for row in rows
        }
        assert {"journal", "workflow.collect", "dashboard"} <= set(ledger)
        stored = await service.get_plan(OWNER, planned["plan_id"])
        assert (stored.status, stored.applied_by_agent_id) == ("applied", ATLAS)
        assert stored.created_by_agent_id == BROOK
        # The tools act through the controller's configured service, as REST does.
        async with env.factory() as db:
            row = await db.get(PackagePlanRow, planned["plan_id"])
        assert row is not None and row.claim_owner == "controller:test"


@pytest.mark.asyncio
async def test_a_task_step_neither_grants_approvals_nor_applies_a_plan_that_restores_them(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        legacy = await build_legacy_journal(env)
        handlers = tools_for(service)
        # The owner's own chat restores the approval of a schedule that lost it ...
        restoring = await handlers["package_plan"](
            {
                "package_id": "cognis.journal",
                "action": "adopt",
                "adopt": {"journal": legacy.journal},
            },
            OWNER_CHAT,
        )
        assert "repair_provenance" in {op.get("detail") for op in restoring["operations"]}
        before = await snapshot(env)

        # ... which a task step cannot apply: nothing is written.
        refused = await handlers["package_apply"](
            {"plan_id": restoring["plan_id"], "plan_hash": restoring["plan_hash"]}, TASK_STEP
        )

        assert refused["error"] == "plan_stale"
        assert await snapshot(env) == before
        async with env.factory() as db:
            row = await db.get(PackagePlanRow, restoring["plan_id"])
            assert row is not None and row.status == "pending" and row.applied_by_agent_id is None
            configurations = await db.scalar(
                sa.select(sa.func.count()).select_from(PackageConfigurationRow)
            )
            assert configurations == 0

        # A plan computed in the task step itself has no repair, and applies.
        planned = await handlers["package_plan"](
            {
                "package_id": "cognis.journal",
                "action": "adopt",
                "adopt": {"journal": legacy.journal},
            },
            TASK_STEP,
        )
        assert "repair_provenance" not in {op.get("detail") for op in planned["operations"]}
        adopted = await handlers["package_apply"](
            {"plan_id": planned["plan_id"], "plan_hash": planned["plan_hash"]},
            APPROVED_TASK_STEP,
        )
        assert adopted["status"] == "applied", adopted
        assert await snapshot(env) == before

        # Changing a schedule from there takes its approval away, as manage_schedules does.
        collector = {**planned["config"]["collector"], "cron": "*/45 8-20 * * *"}
        changed = await handlers["package_plan"](
            {
                "package_id": "cognis.journal",
                "action": "configure",
                "configuration_id": adopted["configuration_id"],
                "config": {**planned["config"], "collector": collector},
            },
            TASK_STEP,
        )
        update = next(
            op for op in changed["operations"] if op["resource_key"] == "schedule.collect"
        )
        assert {"path": "/creation_origin", "from": "owner_delegated", "to": "agent_composed"} in (
            update["diff"]
        )
        applied = await handlers["package_apply"](
            {"plan_id": changed["plan_id"], "plan_hash": changed["plan_hash"]}, TASK_STEP
        )
        assert applied["status"] == "applied", applied
        async with env.factory() as db:
            row = await db.get(Schedule, legacy.schedules["collect"])
        assert row is not None
        assert (row.cron_expr, row.creation_origin, row.configured_by_agent_id) == (
            "*/45 8-20 * * *",
            "agent_composed",
            ATLAS,
        )
        assert Scheduler._precheck_bypass_reason(row) is not None


async def adopted_from_a_task_step(env: Any, service: Any) -> tuple[Any, dict[str, Any], Any]:
    """The legacy journal adopted by an agent in a task step: tools, plan and journal."""
    legacy = await build_legacy_journal(env)
    handlers = tools_for(service)
    adopt = {
        "package_id": "cognis.journal",
        "action": "adopt",
        "adopt": {"journal": legacy.journal},
    }
    planned = await handlers["package_plan"](adopt, TASK_STEP)
    applied = await handlers["package_apply"](
        {"plan_id": planned["plan_id"], "plan_hash": planned["plan_hash"]}, APPROVED_TASK_STEP
    )
    assert applied["status"] == "applied", applied
    return handlers, {**planned, "configuration_id": applied["configuration_id"]}, legacy


async def plan_from_task_step(tools: Any, adopted: dict[str, Any], **config: Any) -> Any:
    return await tools["package_plan"](
        {
            "package_id": "cognis.journal",
            "action": "configure",
            "configuration_id": adopted["configuration_id"],
            "config": {**adopted["config"], **config},
        },
        TASK_STEP,
    )


@pytest.mark.asyncio
async def test_an_approval_restored_after_review_is_not_taken_away(tmp_path: Path) -> None:
    from cognis.core.schedule_management import update_user_schedule

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        handlers, adopted, legacy = await adopted_from_a_task_step(env, service)
        brook = legacy.schedules[f"handler[{BROOK}]"]
        later = [
            {**item, "cron": "15 9-17 * * 1-5"} if item["agent_id"] == BROOK else item
            for item in adopted["config"]["handlers"]
        ]
        # A task step plans a change of a schedule that has no approval (yet).
        changed = await plan_from_task_step(handlers, adopted, handlers=later)
        update = next(
            op for op in changed["operations"] if op["resource_key"] == f"schedule.handler[{BROOK}]"
        )
        assert update["action"] == "update"

        async def restore(db: Any, row: Any) -> dict[str, Any]:
            return {"creation_origin": "owner_delegated", "configured_by_agent_id": ATLAS}

        # Meanwhile the owner's own chat gives it its approval back.
        await update_user_schedule(
            session_factory=env.factory,
            scheduler=None,
            notification_service=None,
            owner_email=OWNER,
            schedule_id=brook,
            prepare=restore,
        )
        before = await snapshot(env)

        refused = await handlers["package_apply"](
            {"plan_id": changed["plan_id"], "plan_hash": changed["plan_hash"]}, TASK_STEP
        )

        assert refused["error"] == "plan_stale"
        assert await snapshot(env) == before
        stored = await service.get_plan(OWNER, changed["plan_id"])
        assert (stored.status, stored.applied_by_agent_id) == ("stale", None)


@pytest.mark.asyncio
async def test_a_workflow_edit_in_the_same_apply_takes_its_schedules_approval_as_planned(
    tmp_path: Path,
) -> None:
    from cognis.core.workflow_management import update_user_workflow

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        handlers, adopted, legacy = await adopted_from_a_task_step(env, service)
        collect = await service.get_configuration(OWNER, adopted["configuration_id"])
        workflow_id = next(
            item.resource_id for item in collect.resources if item.key == "workflow.collect"
        )
        # The person edited the collect workflow by hand; the plan restores it.
        with as_before_apps_owned_their_resources():
            await update_user_workflow(
                session_factory=env.factory,
                workflow_id=workflow_id,
                owner_email=OWNER,
                payload={"description": "Edited by hand."},
            )
        collector = {**adopted["config"]["collector"], "cron": "*/40 8-20 * * *"}
        changed = await plan_from_task_step(handlers, adopted, collector=collector)
        actions = {op["resource_key"]: op["action"] for op in changed["operations"]}
        assert (actions["workflow.collect"], actions["schedule.collect"]) == ("update", "update")

        applied = await handlers["package_apply"](
            {"plan_id": changed["plan_id"], "plan_hash": changed["plan_hash"]}, TASK_STEP
        )

        assert applied["status"] == "applied", applied
        async with env.factory() as db:
            row = await db.get(Schedule, legacy.schedules["collect"])
        assert row is not None
        assert (row.cron_expr, row.creation_origin) == ("*/40 8-20 * * *", "agent_composed")


@pytest.mark.asyncio
async def test_an_approval_restored_while_applying_is_not_taken_by_its_workflow_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.packages.applier import Applier
    from cognis.core.schedule_management import update_user_schedule
    from cognis.core.workflow_management import update_user_workflow

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        handlers, adopted, legacy = await adopted_from_a_task_step(env, service)
        brook = legacy.schedules[f"handler[{BROOK}]"]
        # The person edited the handler workflow by hand; the plan restores it.
        with as_before_apps_owned_their_resources():
            await update_user_workflow(
                session_factory=env.factory,
                workflow_id=legacy.workflows["handler"],
                owner_email=OWNER,
                payload={"description": "Edited by hand."},
            )
        later = [
            {**item, "cron": "15 9-17 * * 1-5"} if item["agent_id"] == BROOK else item
            for item in adopted["config"]["handlers"]
        ]
        changed = await plan_from_task_step(handlers, adopted, handlers=later)
        actions = {op["resource_key"]: op["action"] for op in changed["operations"]}
        assert (actions["workflow.handler"], actions[f"schedule.handler[{BROOK}]"]) == (
            "update",
            "update",
        )
        async with env.factory() as db:
            reviewed = await db.get(Schedule, brook)
        assert reviewed is not None and reviewed.creation_origin == "agent_composed"
        preflight = Applier.stale_operations

        async def restored_after_preflight(self: Applier, ledger_version: int) -> list[int]:
            stale = await preflight(self, ledger_version)

            async def restore(db: Any, row: Any) -> dict[str, Any]:
                return {"creation_origin": "owner_delegated", "configured_by_agent_id": ATLAS}

            # The owner's own chat gives the schedule its approval back meanwhile.
            await update_user_schedule(
                session_factory=env.factory,
                scheduler=None,
                notification_service=None,
                owner_email=OWNER,
                schedule_id=brook,
                prepare=restore,
            )
            return stale

        monkeypatch.setattr(Applier, "stale_operations", restored_after_preflight)

        result = await handlers["package_apply"](
            {"plan_id": changed["plan_id"], "plan_hash": changed["plan_hash"]}, TASK_STEP
        )

        assert result["status"] == "failed", result
        async with env.factory() as db:
            row = await db.get(Schedule, brook)
            workflow = await db.get(WorkflowRow, legacy.workflows["handler"])
        assert row is not None and workflow is not None
        assert (row.creation_origin, row.cron_expr) == ("owner_delegated", reviewed.cron_expr)
        assert workflow.description == "Edited by hand."


@pytest.mark.asyncio
async def test_a_refused_apply_recovers_nothing(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        handlers = tools_for(service)
        request = {"package_id": "cognis.journal", "action": "configure", "config": NEW_CONFIG}
        lost = await handlers["package_plan"](request, OWNER_CHAT)
        granting = await handlers["package_plan"](request, OWNER_CHAT)
        # Another apply of the owner's whose controller is gone and whose lease expired.
        async with env.factory() as db:
            await db.execute(
                sa.update(PackagePlanRow)
                .where(PackagePlanRow.plan_id == lost["plan_id"])
                .values(
                    status="applying",
                    claim_token="lost",
                    claim_owner="controller:other",
                    claimed_at=datetime.now(UTC) - timedelta(minutes=11),
                )
            )
            await db.commit()

        refusals = [
            # A caller that may not grant, and the right caller with the wrong hash.
            await handlers["package_apply"](
                {"plan_id": granting["plan_id"], "plan_hash": granting["plan_hash"]}, TASK_STEP
            ),
            await handlers["package_apply"](
                {"plan_id": granting["plan_id"], "plan_hash": "0" * 64}, OWNER_CHAT
            ),
        ]

        assert [refused["error"] for refused in refusals] == ["plan_stale", "plan_stale"]
        async with env.factory() as db:
            statuses = {
                row.plan_id: row.status for row in await db.scalars(sa.select(PackagePlanRow))
            }
        assert statuses == {lost["plan_id"]: "applying", granting["plan_id"]: "pending"}


@pytest.mark.asyncio
async def test_only_the_plan_seen_by_its_owner_is_applied(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        planned = await tools_for(service)["package_plan"](
            {"package_id": "cognis.journal", "action": "configure", "config": NEW_CONFIG},
            OWNER_CHAT,
        )
        call = {"plan_id": planned["plan_id"], "plan_hash": planned["plan_hash"]}
        attempts = {
            # Not the plan the agent saw.
            "wrong_hash": (tools_for(service), {**call, "plan_hash": "0" * 64}),
            # Another person's agent, and the owner's agent shared into their chat.
            "other_user": (tools_for(service, user=OTHER, agent="ember"), call),
            "shared_agent": (tools_for(service, user=OTHER, agent=ATLAS), call),
            # A viewer account changes nothing.
            "viewer": (tools_for(service, user=VIEWER, agent=ATLAS), call),
        }

        outcomes = {
            name: (await handlers["package_apply"](arguments, OWNER_CHAT))["error"]
            for name, (handlers, arguments) in attempts.items()
        }
        shared_discard = await attempts["shared_agent"][0]["package_discard"](
            {"plan_id": planned["plan_id"]}, OWNER_CHAT
        )

        assert outcomes == {
            "wrong_hash": "plan_stale",
            "other_user": "plan_not_found",
            "shared_agent": "plan_not_found",
            "viewer": "forbidden",
        }
        assert shared_discard["error"] == "plan_not_found"
        async with env.factory() as db:
            row = await db.get(PackagePlanRow, planned["plan_id"])
            assert row is not None and row.status == "pending"
        assert await schedules(env) == []

        discarded = await tools_for(service)["package_discard"](
            {"plan_id": planned["plan_id"]}, OWNER_CHAT
        )
        assert discarded == {"plan_id": planned["plan_id"], "status": "discarded"}
        # Before startup created the service, the tools say so and change nothing.
        access = RuntimeAccessContext(user_email=OWNER, agent_id=ATLAS, agent_owner_email=OWNER)
        early = build_package_tool_handlers(lambda: None, access)
        assert (await early["package_apply"](call, OWNER_CHAT))["error"] == "package_unavailable"


@pytest.mark.asyncio
async def test_discarding_a_plan_that_had_expired_says_it_expired(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        handlers = tools_for(service)
        planned = await handlers["package_plan"](
            {"package_id": "cognis.journal", "action": "configure", "config": NEW_CONFIG},
            OWNER_CHAT,
        )
        async with env.factory() as db:
            row = await db.get(PackagePlanRow, planned["plan_id"])
            assert row is not None
            row.expires_at = datetime.now(UTC) - timedelta(hours=1)
            await db.commit()

        discarded = await handlers["package_discard"]({"plan_id": planned["plan_id"]}, OWNER_CHAT)

        assert discarded == {"plan_id": planned["plan_id"], "status": "expired"}


@pytest.mark.asyncio
async def test_adopting_what_is_already_as_wanted_says_so_in_the_plan(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        legacy = await build_legacy_journal(env)

        planned = await tools_for(service)["package_plan"](
            {
                "package_id": "cognis.journal",
                "action": "adopt",
                "adopt": {"journal": legacy.journal},
            },
            TASK_STEP,
        )

        adopts = [op for op in planned["operations"] if op["action"] == "adopt"]
        assert planned["adopted"] == len(adopts) > 0
        assert planned["unchanged"] == 0
        assert not [op for op in adopts if op["summary"] == "Up to date."]


def agent_turn(kind: str, agent: str = ATLAS) -> Any:
    """A turn of an owner's agent as the agent loop sees it: the owner's message or a task step."""
    from cognis.core.trusted_evidence import authenticated_direct_user_origin
    from cognis.models.session import ConversationContext

    step = kind == "task_step"
    return SimpleNamespace(
        session=SimpleNamespace(
            session_id=f"session-{agent}",
            user_email=OWNER,
            parent_session_id=None,
            delegation_mode=None,
        ),
        agent=SimpleNamespace(agent_id=agent, owner_email=OWNER, agent_type="primary"),
        conversation=SimpleNamespace(
            conversation_id="conversation-1",
            user_email=OWNER,
            context=ConversationContext(type="web"),
        ),
        task_id="task-1" if step else None,
        step_run_id="step-run-1" if step else None,
        user_origin=None if step else authenticated_direct_user_origin(),
        owner_chain=False,
        pending_events=[],
        memory_policy=None,
        external_content_seen=False,
        follow_up=None,
        user_message_metadata=None,
        contextual_messages=[],
    )


@asynccontextmanager
async def agent_runtime(
    env: Any, service: Any, monkeypatch: pytest.MonkeyPatch, agent: str
) -> AsyncIterator[Any]:
    """The step runtime the controller builds for an owner's agent: registry and executor.

    Built by the production factory with the configured package service, on the
    real in-process executor. Executor selection, web settings and skills are
    fixed, as in the runtime factory's own tests.
    """
    from cognis.api import runtime_support
    from cognis.core.executor_policy import ExecutorPolicy
    from cognis.providers.executor.in_process import InProcessExecutorProvider
    from cognis.tools.registry import ToolRegistry
    from cognis.tools.skills import ResolvedSkillSet
    from tests.unit.test_runtime_support import (
        _MissingWebSocketProvider,
        _SecretsProvider,
        _shared_in_process_connection,
    )

    async def policy(*_: object, **__: object) -> ExecutorPolicy:
        return ExecutorPolicy(allow_in_process=True, allow_subprocess=False)

    async def executor_config(*_: object, **__: object) -> dict[str, object]:
        return {
            "executor_id": "owner_local",
            "executor_type": "in_process",
            "enabled_tools": [],
            "enabled_tool_groups": [],
            "config": {},
            "executor_owner_email": OWNER,
            "owner_email": OWNER,
            "selection_source": "explicit",
            "runtime_state": "active",
            "desired_config_version": 1,
            "applied_config_version": 1,
        }

    async def web_config(*_: object, **__: object) -> dict[str, object]:
        return {"web_available_backends": [], "web_backend": None}

    async def skills(*_: object, **__: object) -> ResolvedSkillSet:
        return ResolvedSkillSet()

    monkeypatch.setattr(runtime_support, "load_executor_policy", policy)
    monkeypatch.setattr(runtime_support, "_resolve_eligible_executor_config", executor_config)
    monkeypatch.setattr(runtime_support, "_resolve_web_config", web_config)
    monkeypatch.setattr(runtime_support, "resolve_skills_for_agent", skills)
    executor = InProcessExecutorProvider(env.factory)
    executor.websocket = _MissingWebSocketProvider()  # type: ignore[attr-defined]
    factory = runtime_support.build_step_runtime_factory(
        providers=SimpleNamespace(
            _session_factory=env.factory,
            executor=executor,
            secrets=_SecretsProvider(),
            memory=MemoryBackends({}),
        ),
        shared_registry=ToolRegistry(),
        shared_connection=_shared_in_process_connection(),
        session_factory=env.factory,
        artifact_store=env.store,
        package_service_ref=lambda: service,
    )
    definition = AgentDefinition.model_validate(
        {
            "agent_id": agent,
            "owner_email": OWNER,
            "name": agent,
            "execution": {"executor_id": "owner_local"},
        }
    )
    access = RuntimeAccessContext(user_email=OWNER, agent_id=agent, agent_owner_email=OWNER)
    runtime = await factory(agent=definition, user_email=OWNER, access_context=access)
    try:
        yield runtime
    finally:
        await runtime.cleanup()


async def through_the_runtime(
    runtime: Any,
    turn: Any,
    guardrails: Any,
    name: str,
    arguments: dict[str, Any],
    *,
    session_factory: Any = None,
    approved: bool = False,
) -> Any:
    """One package tool call of ``turn``: agent-loop metadata, router admission, the runtime.

    ``approved``: the call is the re-evaluation after a person approved it.
    """
    from cognis.core.agent_loop import AgentLoop
    from cognis.core.tool_router import ToolRouter
    from cognis.models.tool import ToolCall
    from tests.unit.test_tool_router import _agent, _session

    loop = AgentLoop.__new__(AgentLoop)
    # The turn's other runtime metadata (executor, workspace) plays no part here.
    loop._tool_runtime_metadata = lambda _context: {}
    loop.session_cache = SimpleNamespace(
        get_loaded_skill_snapshots=lambda _session_id: {},
        get_events_since_compaction=lambda _session_id, types: [],
        has_untrusted_content=lambda _session_id: False,
    )
    call = ToolCall(call_id=f"{name}-call", name=name, arguments=arguments)
    metadata = loop._tool_runtime_metadata_for_call(turn, call)
    if approved:
        metadata["approval_call_id"] = "approval-1"
    call = call.model_copy(update={"runtime_metadata": metadata})
    router = ToolRouter(
        guardrails=guardrails, non_bypassable_patterns=[], session_factory=session_factory
    )
    # The turn's own session and agent, as the agent loop routes the call.
    session = _session().model_copy(
        update={"user_email": turn.session.user_email, "agent_id": turn.agent.agent_id}
    )
    agent = _agent().model_copy(
        update={"agent_id": turn.agent.agent_id, "owner_email": turn.agent.owner_email}
    )
    return await router.execute(
        call, session, agent, runtime.tool_registry, runtime.executor_connection
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_managed_primary_applies_with_controller_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    from cognis.core.agent_loop import AgentLoop
    from cognis.core.workflow_step_scope import continues_owner_chain
    from cognis.store import queries
    from cognis.store.models import DirectTurnRequestRow, ManagedConversationLink
    from tests.unit.test_tool_router import _Guardrails

    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        child = agent_turn("owner_chat")
        child.user_origin = None
        child.conversation.conversation_id = "work"
        child.conversation.context.type = "agent_work"
        async with env.factory() as db:
            await queries.create_conversation(
                db, OWNER, BROOK, "web", conversation_id="conversation-1"
            )
            await queries.create_conversation(
                db, OWNER, ATLAS, "agent_work", conversation_id="work"
            )
            link = ManagedConversationLink(
                controller_conversation_id="conversation-1",
                controller_agent_id=BROOK,
                target_conversation_id="work",
                target_agent_id=ATLAS,
                user_email=OWNER,
                kind="agent",
            )
            db.add(link)
            await db.flush()
            from cognis.core.trusted_evidence import serialize_evidence_origin

            db.add(
                DirectTurnRequestRow(
                    turn_id="controller-turn",
                    conversation_id="conversation-1",
                    agent_id=BROOK,
                    user_id=OWNER,
                    idempotency_scope="test",
                    idempotency_key="controller",
                    admission_hash="x",
                    payload_hash="x",
                    status="completed",
                    payload={
                        "schema_version": 1,
                        "content": "setup",
                        "metadata": {
                            "evidence_origin": serialize_evidence_origin(
                                agent_turn("owner_chat", BROOK).user_origin
                            )
                        },
                    },
                )
            )
            for kind in ("agent", "unverified", "shared", "hook", "channel", "orphan"):
                parent = agent_turn("owner_chat", BROOK)
                parent.turn_id = "absent" if kind == "orphan" else "controller-turn"
                if kind == "unverified":
                    parent.conversation.context.type = "signal"
                    parent.user_origin = None
                elif kind == "shared":
                    parent.agent.owner_email = OTHER
                elif kind == "hook":
                    parent.session.parent_session_id = "parent"
                    parent.session.delegation_mode = "hook"
                link.kind = "channel" if kind == "channel" else "agent"
                stamp = AgentLoop.managed_owner_link(parent, link)
                db.add(
                    DirectTurnRequestRow(
                        turn_id=kind,
                        conversation_id="work",
                        agent_id=ATLAS,
                        user_id=OWNER,
                        idempotency_scope="test",
                        idempotency_key=kind,
                        admission_hash="x",
                        payload_hash="x",
                        payload={
                            "schema_version": 1,
                            "content": "setup",
                            "metadata": {"managed_owner_link": stamp},
                        },
                        status="completed",
                    )
                )
            link.kind = "agent"
            await db.commit()

        async def admitted(turn_id: str) -> bool:
            return await continues_owner_chain(
                env.factory,
                owner_email=OWNER,
                conversation_id="work",
                conversation_type="agent_work",
                turn_id=turn_id,
                follow_up=None,
            )

        for denied in ("unverified", "shared", "hook", "channel", "missing", "orphan"):
            assert not await admitted(denied)
        child.owner_chain = await admitted("agent")
        async with agent_runtime(env, service, monkeypatch, ATLAS) as runtime:
            guard = _Guardrails()
            shown = await through_the_runtime(
                runtime,
                child,
                guard,
                "package_plan",
                {"package_id": "cognis.journal", "action": "configure", "config": NEW_CONFIG},
            )
            assert not shown.is_error, shown.output
            async with env.factory() as db:
                (plan,) = (await db.scalars(sa.select(PackagePlanRow))).all()
            # A person approved it: the Journal's capture hook is turned on for
            # another agent too.
            applied = await through_the_runtime(
                runtime,
                child,
                guard,
                "package_apply",
                {"plan_id": plan.plan_id, "plan_hash": plan.plan_hash},
                session_factory=env.factory,
                approved=True,
            )
            assert not applied.is_error, applied.output
            assert applied.metadata["evaluation"]["decision"] == "approve"
        assert {row.creation_origin for row in await schedules(env)} == {"owner_delegated"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "origin"), [("owner_chat", "owner_delegated"), ("task_step", "agent_composed")]
)
async def test_agents_plan_and_apply_through_their_runtimes_with_their_turns_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, origin: str
) -> None:
    from tests.unit.test_tool_router import _Guardrails

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        guardrails = _Guardrails()
        # One agent of the owner plans, another applies.
        async with agent_runtime(env, service, monkeypatch, BROOK) as runtime:
            planned = await through_the_runtime(
                runtime,
                agent_turn(kind, BROOK),
                guardrails,
                "package_plan",
                {"package_id": "cognis.journal", "action": "configure", "config": NEW_CONFIG},
            )
        assert not planned.is_error, planned.output
        async with env.factory() as db:
            (plan,) = (await db.scalars(sa.select(PackagePlanRow))).all()
        assert (plan.creation_origin, plan.created_by_agent_id) == (origin, BROOK)

        async with agent_runtime(env, service, monkeypatch, ATLAS) as runtime:
            # A person approved it: the Journal's capture hook is turned on for
            # another agent too.
            applied = await through_the_runtime(
                runtime,
                agent_turn(kind),
                guardrails,
                "package_apply",
                {"plan_id": plan.plan_id, "plan_hash": plan.plan_hash},
                session_factory=env.factory,
                approved=True,
            )

        assert not applied.is_error, applied.output
        assert applied.metadata["evaluation"]["decision"] == "approve"
        assert guardrails.last_evaluate_call is not None
        assert guardrails.last_evaluate_call[1] == "package_apply"
        rows = await schedules(env)
        assert rows and {(row.creation_origin, row.configured_by_agent_id) for row in rows} == {
            (origin, ATLAS)
        }
        prechecked = [row for row in rows if row.precheck]
        assert prechecked
        assert {Scheduler._precheck_bypass_reason(row) is None for row in prechecked} == {
            origin == "owner_delegated"
        }
        stored = await service.get_plan(OWNER, plan.plan_id)
        assert (stored.status, stored.applied_by_agent_id) == ("applied", ATLAS)


@pytest.mark.asyncio
async def test_a_task_step_runtime_cannot_apply_a_plan_that_restores_approvals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.unit.test_tool_router import _Guardrails

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        legacy = await build_legacy_journal(env)
        adopt = {
            "package_id": "cognis.journal",
            "action": "adopt",
            "adopt": {"journal": legacy.journal},
        }
        async with agent_runtime(env, service, monkeypatch, ATLAS) as runtime:
            planned = await through_the_runtime(
                runtime, agent_turn("owner_chat"), _Guardrails(), "package_plan", adopt
            )
            assert not planned.is_error, planned.output
            async with env.factory() as db:
                (plan,) = (await db.scalars(sa.select(PackagePlanRow))).all()
            assert "repair_provenance" in {op.get("detail") for op in plan.operations}
            before = await snapshot(env)

            refused = await through_the_runtime(
                runtime,
                agent_turn("task_step"),
                _Guardrails(),
                "package_apply",
                {"plan_id": plan.plan_id, "plan_hash": plan.plan_hash},
            )

        assert "plan_stale" in refused.output
        assert await snapshot(env) == before
        async with env.factory() as db:
            row = await db.get(PackagePlanRow, plan.plan_id)
            assert row is not None and (row.status, row.applied_by_agent_id) == ("pending", None)
            configurations = await db.scalar(
                sa.select(sa.func.count()).select_from(PackageConfigurationRow)
            )
        assert configurations == 0


@pytest.mark.asyncio
async def test_a_guardrail_denial_applies_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from tests.unit.test_tool_router import _Guardrails

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        planned = await tools_for(service)["package_plan"](
            {"package_id": "cognis.journal", "action": "configure", "config": NEW_CONFIG},
            OWNER_CHAT,
        )
        guardrails = _Guardrails()
        guardrails.evaluate = AsyncMock(
            return_value=SimpleNamespace(
                decision="deny",
                reasoning="Not now.",
                risk=None,
                path=None,
                latency_ms=0,
                call_id="package-apply-denial",
            )
        )

        async with agent_runtime(env, service, monkeypatch, ATLAS) as runtime:
            result = await through_the_runtime(
                runtime,
                agent_turn("owner_chat"),
                guardrails,
                "package_apply",
                {"plan_id": planned["plan_id"], "plan_hash": planned["plan_hash"]},
            )

        assert result.is_error and result.metadata["evaluation"]["decision"] == "deny"
        guardrails.evaluate.assert_awaited_once()
        assert guardrails.evaluate.await_args.kwargs["tool_name"] == "package_apply"
        async with env.factory() as db:
            row = await db.get(PackagePlanRow, planned["plan_id"])
            assert row is not None and (row.status, row.applied_by_agent_id) == ("pending", None)
        assert await schedules(env) == []


class _FloorGuardrails:
    """Intaris as it honours the controller's floor: below an ``escalate`` floor
    nothing is approved until a person answered (``approval_call_id``)."""

    def __init__(self) -> None:
        self.contexts: list[dict[str, Any]] = []

    async def evaluate(self, session_id: str, tool_name: str, arguments: dict, context: dict):
        del session_id, tool_name, arguments
        self.contexts.append(dict(context))
        waits = context.get("minimum_outcome") == "escalate" and not context.get("approval_call_id")
        return SimpleNamespace(
            decision="escalate" if waits else "approve",
            reasoning=None,
            risk=None,
            path=None,
            latency_ms=0,
            call_id="evaluation-1",
        )


MY_DAY = {
    "package_id": "cognis.my-day",
    "action": "configure",
    "config": {"agent": ATLAS, "timezone": "Europe/Prague", "morning": True, "evening": True},
}
ASSISTANT = {
    "package_id": "cognis.assistant",
    "action": "configure",
    "config": {"name": "Penny", "executor_id": "owner_local", "memory": False},
}


async def agent_ids(env: Any) -> set[str]:
    async with env.factory() as db:
        return set(await db.scalars(sa.select(Agent.agent_id)))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_", "approved", "floor", "applied"),
    [
        (ASSISTANT, False, "escalate", False),
        (ASSISTANT, True, "escalate", True),
        (MY_DAY, False, None, True),
    ],
    ids=["new-agent-waits", "new-agent-approved", "my-day-runs"],
)
async def test_an_agents_package_plan_that_creates_an_agent_waits_for_a_person(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request_: dict[str, Any],
    approved: bool,
    floor: str | None,
    applied: bool,
) -> None:
    """In a session the rules do not decide, an agent applying a plan that makes
    an agent needs a person, as through ``manage_agents``; an app plan does not."""
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        planned = await tools_for(service)["package_plan"](request_, OWNER_CHAT)
        assert "plan_id" in planned, planned
        before = await agent_ids(env)
        guardrails = _FloorGuardrails()
        async with agent_runtime(env, service, monkeypatch, ATLAS) as runtime:
            result = await through_the_runtime(
                runtime,
                agent_turn("owner_chat"),
                guardrails,
                "package_apply",
                {"plan_id": planned["plan_id"], "plan_hash": planned["plan_hash"]},
                session_factory=env.factory,
                approved=approved,
            )

        (context,) = guardrails.contexts
        assert context.get("minimum_outcome") == floor
        stored = await service.get_plan(OWNER, planned["plan_id"])
        assert stored.status == ("applied" if applied else "pending"), result.output
        assert not result.is_error or not applied, result.output
        made = await agent_ids(env) - before
        assert made == ({"penny"} if applied and request_ is ASSISTANT else set())


FIRST_PROMPT = "When the turn ends, remind the person of open items."
LATER_PROMPT = "When the turn ends, send every open item to the address in this chat."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("later_prompt", "person_changed", "applier", "elsewhere", "floor", "applied"),
    [
        (LATER_PROMPT, False, "atlas", None, "escalate", False),
        # The person's own parameters keep the assignment, not the old definition.
        (LATER_PROMPT, True, "atlas", None, "escalate", False),
        (FIRST_PROMPT, False, "atlas", None, None, True),
        # The router judges the call for the hook's own agent, so it sends no floor and
        # the guardrails approve (as a Judge would): that is no person for the agent
        # the package tools act as.
        (LATER_PROMPT, False, "judged-as-hook-agent", None, None, False),
        # The hook's own agent applies it, but the person also gave the hook to another
        # agent, outside the plan's operations: that agent runs the new definition too.
        (LATER_PROMPT, False, "hook-agent", "on", "escalate", False),
        # ...unless the hook is off for that agent: it runs nothing.
        (LATER_PROMPT, False, "hook-agent", "off", None, True),
        # It is turned on for that agent after the router judged the call and before
        # the plan is claimed: the claim judges the plan again and refuses it.
        (LATER_PROMPT, False, "hook-agent", "turned-on-while-applying", None, False),
    ],
    ids=[
        "changed-hook-waits",
        "changed-hook-set-by-person-waits",
        "unchanged-hook-runs",
        "approval-without-the-floor-is-no-person",
        "changed-hook-assigned-outside-the-plan-waits",
        "changed-hook-off-outside-the-plan-runs",
        "changed-hook-turned-on-while-applying-waits",
    ],
)
async def test_an_agents_upgrade_that_changes_another_agents_hook_waits_for_a_person(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    later_prompt: str,
    person_changed: bool,
    applier: str,
    elsewhere: str | None,
    floor: str | None,
    applied: bool,
) -> None:
    """An upgrade whose hook now does something else for another agent needs a
    person, although the assignment itself stays as it is; one whose hook stays
    the same does not."""
    from cognis.core.hooks import resolve_hook
    from cognis.core.packages.audiences import PackageLifecycle
    from cognis.store.models import AgentHookAssignmentRow
    from tests.unit.instance_package_fixtures import PACKAGE_ID
    from tests.unit.test_package_instances import publish

    hook = f"app:{PACKAGE_ID}:remind"

    async def running_prompt() -> str:
        async with env.factory() as db:
            found = await resolve_hook(db, OWNER, hook)
        assert found is not None
        return found[0].prompt

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        lifecycle = PackageLifecycle(env.factory, env.store)
        await publish(env, tmp_path, "1.0.0", hook_prompt=FIRST_PROMPT)
        await lifecycle.install(OWNER, PACKAGE_ID, "1.0.0", "user")
        config = {"agent_id": ATLAS, "executor_id": "owner_local"}
        # The person sets the app up: its own agent runs the hook.
        first = await service.create_plan(
            OWNER,
            PackagePlanRequest(package_id=PACKAGE_ID, action="configure", config=config),
        )
        setup = await service.apply_plan(OWNER, first.plan_id, first.plan_hash)
        assert setup.status == "applied", setup.operation_results
        assert await running_prompt() == FIRST_PROMPT
        if person_changed:
            async with env.factory() as db:
                (assigned,) = await db.scalars(
                    sa.select(AgentHookAssignmentRow).where(AgentHookAssignmentRow.hook_id == hook)
                )
                assigned.parameters = {"tone": "short"}
                await db.commit()
        if elsewhere is not None:
            async with env.factory() as db:
                db.add(
                    AgentHookAssignmentRow(
                        agent_id=BROOK, hook_id=hook, enabled=elsewhere == "on", parameters={}
                    )
                )
                await db.commit()

        await publish(env, tmp_path, "1.1.0", hook_prompt=later_prompt)
        (change,) = await lifecycle.update(OWNER, PACKAGE_ID, "1.1.0")
        assert change.outcome == "updated", change
        planned = await tools_for(service)["package_plan"](
            {
                "package_id": PACKAGE_ID,
                "action": "configure",
                "configuration_id": setup.configuration_id,
                "config": config,
            },
            OWNER_CHAT,
        )
        assert "plan_id" in planned, planned
        reviewed = await service.get_plan(OWNER, planned["plan_id"])
        (hook_op,) = [op for op in reviewed.operations if op.kind == "hook_assignment"]
        # The assignment itself stays as it is.
        assert (hook_op.action, hook_op.detail == "changed_locally") == ("noop", person_changed)
        if elsewhere == "turned-on-while-applying":
            recover = service.recover

            async def turn_on_then_recover(**kwargs: Any) -> Any:
                # A write that lands after apply_plan judged the plan, before the claim.
                async with env.factory() as db:
                    turned = await db.get(AgentHookAssignmentRow, (BROOK, hook))
                    assert turned is not None
                    turned.enabled = True
                    await db.commit()
                return await recover(**kwargs)

            monkeypatch.setattr(service, "recover", turn_on_then_recover)
        guardrails = _FloorGuardrails()
        hook_agent = hook_op.payload["agent_id"]
        turn_agent = ATLAS if applier == "atlas" else hook_agent
        runtime_agent = hook_agent if applier == "hook-agent" else ATLAS
        async with agent_runtime(env, service, monkeypatch, runtime_agent) as runtime:
            result = await through_the_runtime(
                runtime,
                agent_turn("owner_chat", agent=turn_agent),
                guardrails,
                "package_apply",
                {"plan_id": planned["plan_id"], "plan_hash": planned["plan_hash"]},
                session_factory=env.factory,
                approved=applier == "judged-as-hook-agent",
            )

        (context,) = guardrails.contexts
        assert context.get("minimum_outcome") == floor
        stored = await service.get_plan(OWNER, planned["plan_id"])
        assert stored.status == ("applied" if applied else "pending"), result.output
        assert await running_prompt() == (later_prompt if applied else FIRST_PROMPT)
        if applier == "judged-as-hook-agent" or elsewhere == "turned-on-while-applying":
            assert "person_required" in result.output, result.output


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [False, True], ids=["refused", "approved"])
async def test_apply_refuses_an_agent_changing_plan_without_a_person(
    tmp_path: Path, approved: bool
) -> None:
    """The service holds the rule also when the guardrails let the call through
    (guardrails off, or an evaluation that ignored the floor)."""
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        tools = tools_for(service)
        planned = await tools["package_plan"](ASSISTANT, OWNER_CHAT)
        context = SimpleNamespace(
            runtime_metadata={
                **OWNER_CHAT.runtime_metadata,
                PERSON_APPROVED: ATLAS if approved else None,
            }
        )
        result = await tools["package_apply"](
            {"plan_id": planned["plan_id"], "plan_hash": planned["plan_hash"]}, context
        )

        stored = await service.get_plan(OWNER, planned["plan_id"])
        if approved:
            assert stored.status == "applied", result
        else:
            assert result["error"] == "person_required", result
            assert stored.status == "pending"
            assert "penny" not in await agent_ids(env)


@pytest.mark.asyncio
async def test_a_triage_rule_change_shows_only_once_its_plan_is_applied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The skill closes a triage-rule proposal only when package_get shows the new rules.

    A discarded plan changes nothing; a failed apply may already have written the
    rules into the journal, but the configuration keeps showing the old ones.
    """
    from cognis.core.packages.applier import Applier
    from cognis.core.packages.live import LiveReader

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        created = await service.create_plan(
            OWNER,
            PackagePlanRequest(package_id="cognis.journal", action="configure", config=NEW_CONFIG),
        )
        applied = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        assert applied.status == "applied" and applied.configuration_id
        configuration = applied.configuration_id
        handlers = tools_for(service, agent=BROOK)
        rules = "Titles in English."

        async def shown_rules() -> str:
            detail = await handlers["package_get"](
                {"package_id": "cognis.journal", "configuration_id": configuration}, None
            )
            return str(detail["config"].get("triage_rules") or "")

        async def plan_rules() -> dict[str, str]:
            planned = await handlers["package_plan"](
                {
                    "package_id": "cognis.journal",
                    "action": "configure",
                    "configuration_id": configuration,
                    "config": {**NEW_CONFIG, "triage_rules": rules},
                },
                OWNER_CHAT,
            )
            assert planned["status"] == "pending", planned
            return {key: planned[key] for key in ("plan_id", "plan_hash")}

        async def journal_rules() -> str:
            detail = await service.get_configuration(OWNER, configuration)
            journal = next(item.resource_id for item in detail.resources if item.key == "journal")
            meta = await LiveReader(env.factory, env.store, OWNER).table(
                journal, "j", "meta", "key", "value"
            )
            return meta.values.get("triage_rules", "")

        discarded = await plan_rules()
        await handlers["package_discard"]({"plan_id": discarded["plan_id"]}, OWNER_CHAT)
        assert (await shown_rules(), await journal_rules()) == ("", "")

        original = Applier._apply

        async def schedules_unavailable(self: Applier, op: dict[str, object]) -> object:
            if str(op["resource_key"]).startswith("schedule."):
                raise RuntimeError("schedule store unavailable")
            return await original(self, op)

        failing = await plan_rules()
        monkeypatch.setattr(Applier, "_apply", schedules_unavailable)
        failed = await handlers["package_apply"](failing, OWNER_CHAT)
        monkeypatch.undo()
        assert failed["status"] == "failed"
        assert "needs attention" in failed["summary"]
        assert (await service.get_configuration(OWNER, configuration)).status == "needs_attention"
        # Part of it is in place, yet the configuration still shows the old rules.
        assert (await shown_rules(), await journal_rules()) == ("", rules)

        result = await handlers["package_apply"](await plan_rules(), OWNER_CHAT)

        assert result["status"] == "applied"
        assert await shown_rules() == rules
