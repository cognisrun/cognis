"""A person's write that commits between an app's read and its write.

On SQLite a SELECT runs outside the write transaction and FOR UPDATE does nothing, so a
value an app write decided on can change before the write. The write must notice
(nothing affected: stale) instead of writing over the person's change. On PostgreSQL
the app's row lock makes the person's write wait until the app's commits; the person's
write then applies on top. Either way nothing the person wrote is lost.

``Race`` runs the person's write on a second connection right before the first write
statement the app's transaction sends after it read the agent.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError
from sqlalchemy.util import await_only

from cognis.core.hooks import HookAssignmentChanged, manage_hooks, write_hook_assignment
from cognis.core.packages.agent_resources import assignment_digest
from cognis.models.hooks import HookAssignment
from cognis.store.models import Agent, AgentHookAssignmentRow
from tests.unit.package_env import ATLAS, OWNER, PackageEnv, package_env
from tests.unit.test_package_agent_templates import (
    ASSISTANT,
    apply,
    config,
    make_service,
    reconfigure,
    set_up,
)

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
LEARNING = "system:self-improvement"


class Race:
    """Run ``competitor`` once, before the first write of the transaction that read an
    agent while ``active`` (or before the first statement that starts with ``before``);
    records whether it committed or had to wait."""

    def __init__(
        self,
        env: PackageEnv,
        competitor: Callable[[Any], Awaitable[None]],
        *,
        before: str | None = None,
    ) -> None:
        self.env = env
        self.competitor = competitor
        self.before = before
        self.active = False
        self.readers: set[int] = set()
        self.outcome: str | None = None

    def _before(self, conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if not self.active or self.outcome is not None:
            return
        text = " ".join(statement.split()).upper()
        if self.before is not None:
            fire = text.startswith(self.before)
        elif text.startswith("SELECT") and " FROM AGENTS " in f"{text} ":
            self.readers.add(id(conn))
            fire = False
        else:
            fire = text.startswith(("INSERT", "UPDATE", "DELETE")) and id(conn) in self.readers
        if fire:
            self.outcome = "running"
            await_only(self._compete())

    async def _compete(self) -> None:
        try:
            async with self.env.factory() as db:
                if db.get_bind().dialect.name == "postgresql":
                    await db.execute(sa.text("SET LOCAL lock_timeout = '300ms'"))
                await self.competitor(db)
                await db.commit()
            self.outcome = "committed"
        except DBAPIError:
            # PostgreSQL: the app holds the agent's row lock.
            self.outcome = "waited"

    @contextmanager
    def armed(self) -> Iterator[None]:
        event.listen(self.env.engine.sync_engine, "before_cursor_execute", self._before)
        self.active = True
        try:
            yield
        finally:
            self.active = False
            event.remove(self.env.engine.sync_engine, "before_cursor_execute", self._before)


async def learning(env: PackageEnv) -> tuple[bool, bool] | None:
    async with env.factory() as db:
        row = await db.get(AgentHookAssignmentRow, ("penny", LEARNING))
        return None if row is None else (row.enabled, row.run_separately)


@BACKENDS
async def test_an_app_hook_write_never_undoes_a_person_turning_it_off(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        await set_up(service, ASSISTANT, config(memory=False))
        assert await learning(env) == (True, False)

        async def person_turns_it_off(db: Any) -> None:
            await manage_hooks(
                db,
                owner=OWNER,
                action="hook_assignments_put",
                agent_id="penny",
                assignment={"hook_id": LEARNING, "enabled": False},
            )

        race = Race(env, person_turns_it_off)
        async with env.factory() as db:
            seen = assignment_digest(await db.get(AgentHookAssignmentRow, ("penny", LEARNING)))
        with race.armed():
            try:
                async with env.factory() as db:
                    # The app changes the assignment it set, as reviewed.
                    await write_hook_assignment(
                        db,
                        OWNER,
                        "penny",
                        LEARNING,
                        HookAssignment(hook_id=LEARNING, enabled=True, run_separately=True),
                        expect=seen,
                        by_app=True,
                    )
                    await db.commit()
                app = "applied"
            except HookAssignmentChanged:
                app = "stale"

        if race.outcome == "waited":
            # PostgreSQL: the person's write waited for the app's and applies after it.
            assert (backend, app) == ("postgres", "applied")
            async with env.factory() as db:
                await person_turns_it_off(db)
                await db.commit()
        else:
            assert (backend, race.outcome, app) == ("sqlite", "committed", "stale")
        # The person's assignment, whole.
        assert await learning(env) == (False, False)


@BACKENDS
async def test_an_app_agent_write_never_drops_a_persons_concurrent_change(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.packages.applier import Applier

    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        setup = await set_up(service, ASSISTANT, config())
        without_memory = await reconfigure(service, ASSISTANT, setup, config(memory=False))

        async def person_turns_analytics_on(db: Any) -> None:
            row = await db.get(Agent, "penny")
            row.capabilities = {**row.capabilities, "analytics_enabled": True}

        race = Race(env, person_turns_analytics_on)
        write_agent = Applier._agent

        async def racing(self: Applier, *args: Any) -> Any:
            with race.armed():
                return await write_agent(self, *args)

        monkeypatch.setattr(Applier, "_agent", racing)
        result = await apply(service, without_memory)
        monkeypatch.undo()

        async with env.factory() as db:
            capabilities = (await db.get(Agent, "penny")).capabilities
        if race.outcome == "waited":
            assert (backend, result.status) == ("postgres", "applied")
            async with env.factory() as db:
                await person_turns_analytics_on(db)
                await db.commit()
            async with env.factory() as db:
                capabilities = (await db.get(Agent, "penny")).capabilities
            assert (capabilities["analytics_enabled"], capabilities["memory_backend"]) == (
                True,
                "none",
            )
        else:
            assert (backend, race.outcome, result.status) == ("sqlite", "committed", "failed")
            assert capabilities["analytics_enabled"] is True
            assert capabilities["memory_backend"] != "none"


# SQLite: the operation's receipt takes the write lock before the agent is inserted, so
# nobody can make an agent with the same ID in between.
@pytest.mark.parametrize("backend", ["postgres"])
async def test_an_agent_made_meanwhile_with_the_same_id_makes_the_plan_stale(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.packages.applier import Applier
    from cognis.store.queries import create_agent
    from tests.unit.test_package_agent_templates import plan

    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        made = await plan(service, ASSISTANT, action="configure", config=config())

        async def person_makes_penny(db: Any) -> None:
            await create_agent(db, agent_id="penny", owner_email=OWNER, name="Penny (mine)")

        race = Race(env, person_makes_penny, before="INSERT INTO AGENTS")
        write_agent = Applier._agent

        async def racing(self: Applier, *args: Any) -> Any:
            with race.armed():
                return await write_agent(self, *args)

        monkeypatch.setattr(Applier, "_agent", racing)
        result = await apply(service, made)
        monkeypatch.undo()

        assert (race.outcome, result.status) == ("committed", "failed")
        (index,) = [op.index for op in made.operations if op.kind == "agent"]
        assert result.operation_results[index].error_code == "changed_since_review"
        async with env.factory() as db:
            assert (await db.get(Agent, "penny")).name == "Penny (mine)"


@BACKENDS
async def test_a_tools_edit_never_drops_an_opt_out_made_meanwhile(
    tmp_path: Path, backend: str
) -> None:
    from cognis.core.agent_management import (
        AgentManagementDependencies,
        AgentManagementError,
        handle_agent_management_action,
    )

    class Events:
        async def publish(self, event: object) -> None:
            return None

    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        await set_up(service, ASSISTANT, config(memory=False))

        async def person_turns_learning_off(db: Any) -> None:
            await manage_hooks(
                db,
                owner=OWNER,
                action="hook_assignments_put",
                agent_id="penny",
                assignment={"hook_id": LEARNING, "enabled": False},
            )

        deps = AgentManagementDependencies(session_factory=env.factory, event_bus=Events())
        deps.assignable_tools = []
        race = Race(env, person_turns_learning_off)
        with race.armed():
            try:
                # The person (or an agent) edits the agent's tools meanwhile.
                await handle_agent_management_action(
                    deps=deps,
                    actor_email=OWNER,
                    current_agent_id=ATLAS,
                    arguments={"action": "tools_set", "agent_id": "penny", "disabled_tools": []},
                )
                edit = "applied"
            except AgentManagementError:
                edit = "conflict"

        if race.outcome == "waited":
            assert (backend, edit) == ("postgres", "applied")
            async with env.factory() as db:
                await person_turns_learning_off(db)
                await db.commit()
        else:
            assert (backend, race.outcome, edit) == ("sqlite", "committed", "conflict")
        async with env.factory() as db:
            tools = (await db.get(Agent, "penny")).tools
        assert tools["hook_opt_outs"] == [LEARNING]
