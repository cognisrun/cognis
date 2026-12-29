"""An app's setting that names one of its agent's profiles, on real services."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.core.packages.config_schema import ConfigSchemaError, check_schema
from cognis.core.packages.planner import PackageError
from cognis.store.models import Agent, Schedule, WorkflowRow
from tests.unit.package_env import ATLAS, BROOK, OWNER, PackageEnv, package_env
from tests.unit.test_package_instances import (
    BACKENDS,
    apply,
    configure,
    get,
    lifecycle,
    publish,
    service,
)

pytestmark = pytest.mark.asyncio

FIELD = {
    "reading_profile": {
        "type": "string",
        "title": "Profile for reading",
        "default": "",
        "x-cognis": "agent_profile",
        "x-cognis-profile-of": "agent_id",
    }
}


async def give_profiles(env: PackageEnv, agent_id: str, profiles: dict[str, Any]) -> None:
    async with env.factory() as db:
        (await db.get(Agent, agent_id)).agent_profiles = profiles
        await db.commit()


async def live(env: PackageEnv) -> tuple[str | None, str | None]:
    """The profile on the live schedule, and the one on the live workflow's step."""
    async with env.factory() as db:
        schedule = await db.scalar(sa.select(Schedule).where(Schedule.name == "Notes"))
        workflow = await db.get(WorkflowRow, schedule.workflow_id)
        return schedule.agent_profile_id, workflow.definition["steps"][0].get("agent_profile_id")


async def install(env: PackageEnv, tmp_path: Path, version: str = "1.0.0") -> None:
    await publish(
        env,
        tmp_path,
        version,
        config=FIELD,
        schedule_profile={"$eval": "config.reading_profile"},
        step_profile={"$eval": "config.reading_profile"},
    )


@BACKENDS
async def test_a_chosen_profile_reaches_the_schedule_and_the_step(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await give_profiles(env, ATLAS, {"light": {}, "off": {"enabled": False}})
        await install(env, tmp_path)
        await get(env, "1.0.0")
        result = await apply(env, await configure(env))
        assert result.status == "applied"
        assert await live(env) == (None, None)

        for refused in ("missing", "off"):
            with pytest.raises(PackageError) as error:
                await configure(
                    env,
                    configuration_id=result.configuration_id,
                    config={"agent_id": ATLAS, "reading_profile": refused},
                )
            assert error.value.status == 422
            (problem,) = error.value.details["errors"]
            assert problem["path"] == "/reading_profile"
            assert f"no usable profile named “{refused}”" in problem["message"]

        chosen = {"agent_id": ATLAS, "reading_profile": "light"}
        plan = await configure(env, configuration_id=result.configuration_id, config=chosen)
        schedule = next(op for op in plan.operations if op.resource_key == "schedule.notes")
        assert "/agent_profile_id" in [change.path for change in schedule.diff]
        assert (await apply(env, plan)).status == "applied"
        assert await live(env) == ("light", "light")
        again = await configure(env, configuration_id=result.configuration_id, config=chosen)
        assert {op.action for op in again.operations} == {"noop"}

        # Another agent has its own profiles.
        with pytest.raises(PackageError):
            await configure(
                env,
                configuration_id=result.configuration_id,
                config={"agent_id": BROOK, "reading_profile": "light"},
            )
        await give_profiles(env, BROOK, {"light": {}})
        moved = {"agent_id": BROOK, "reading_profile": "light"}
        plan = await configure(env, configuration_id=result.configuration_id, config=moved)
        assert (await apply(env, plan)).status == "applied"
        assert await live(env) == ("light", "light")

        plan = await configure(
            env, configuration_id=result.configuration_id, config={"agent_id": BROOK}
        )
        assert (await apply(env, plan)).status == "applied"
        assert await live(env) == (None, None)


@BACKENDS
async def test_a_profile_deleted_later_shows_in_health(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        await give_profiles(env, ATLAS, {"light": {}})
        await install(env, tmp_path)
        await get(env, "1.0.0")
        plan = await configure(env, config={"agent_id": ATLAS, "reading_profile": "light"})
        result = await apply(env, plan)
        packages = service(env)
        codes = lambda detail: [issue.code for issue in detail.health.issues]  # noqa: E731
        assert codes(await packages.get_configuration(OWNER, result.configuration_id)) == []

        await give_profiles(env, ATLAS, {})
        detail = await packages.get_configuration(OWNER, result.configuration_id)
        assert codes(detail) == ["profile_missing"]
        assert detail.health.status == "warning"


@BACKENDS
async def test_a_setup_made_before_the_field_keeps_its_schedule(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await give_profiles(env, ATLAS, {"light": {}})
        await publish(env, tmp_path, "1.0.0")
        await get(env, "1.0.0")
        result = await apply(env, await configure(env))
        # A package that has no such setting leaves a profile set on the schedule alone.
        async with env.factory() as db:
            await db.execute(sa.update(Schedule).values(agent_profile_id="light"))
            await db.commit()
        same = await configure(env, configuration_id=result.configuration_id)
        assert {op.action for op in same.operations} == {"noop"}
        async with env.factory() as db:
            await db.execute(sa.update(Schedule).values(agent_profile_id=None))
            await db.commit()

        await install(env, tmp_path, "1.1.0")
        await lifecycle(env).update(OWNER, "local.alice.notes", "1.1.0")
        update = await configure(env, configuration_id=result.configuration_id)
        assert {op.action for op in update.operations} == {"noop"}


async def test_the_field_must_name_the_agent_field_next_to_it() -> None:
    agent = {"type": "string", "x-cognis": "agent"}
    check_schema({"type": "object", "properties": {"agent_id": agent, **FIELD}})
    alone = {"type": "string", "x-cognis": "agent_profile"}
    for properties in (
        {"agent_id": agent, "profile": alone},
        FIELD,
        {"agent_id": {"type": "string"}, **FIELD},
        {"agent_id": agent, "profile": {"type": "string", "x-cognis-profile-of": "agent_id"}},
    ):
        with pytest.raises(ConfigSchemaError):
            check_schema({"type": "object", "properties": properties})
