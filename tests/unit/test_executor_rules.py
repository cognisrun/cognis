"""Who sets an agent's executor rules, who sees them, and whom a piece of work serves."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from cognis.api.app import create_app
from cognis.api.runtime_support import _resolve_eligible_executor_config
from cognis.core.agent_management import AgentManagementDependencies
from cognis.core.executor_policy import ExecutorPolicy
from cognis.core.executor_rules import (
    ExecutorRulesError,
    recorded_audience,
    validate_executor_rules,
    with_recorded_audience,
    without_executor_names,
    work_audience,
)
from cognis.core.runtime import ExecutorRulesInvalid
from cognis.models.agent import AgentDefinition
from cognis.models.task import WorkOrigin, task_input_result_data
from cognis.runtime_context import RuntimeAccessContext
from cognis.store import queries
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import (
    AgentHookRunRow,
    Base,
    ManagedConversationLink,
    Schedule,
    Task,
)
from cognis.tools.builtin.agent_management import handle_agent_management_tool
from cognis.tools.builtin.schedule import handle_schedule_tool
from tests.unit.test_agent_sharing import _auth_headers
from tests.unit.test_federation_two_instances import private_database

OWNER = "alice@example.com"
COLLEAGUE = "carol@example.com"
RULE = {"when": {"audience": ["federated"]}, "executor_id": "exec-isolated"}


# ------------------------------------------------------------------------------ the shape


@pytest.mark.parametrize(
    ("rules", "message"),
    [
        ({}, "executor_rules must be a list of rules"),
        ([{"executor_id": "e"}], "executor_rules[0].when: Field required"),
        (
            [{"when": {"audience": []}, "executor_id": "e"}],
            "executor_rules[0].when.audience: List should have at least 1 item",
        ),
        (
            [RULE, {"when": {"audience": ["friends"]}, "executor_id": "e"}],
            "executor_rules[1].when.audience[0]: Input should be 'shared', 'federated' or",
        ),
        ([{"when": {"audience": ["shared"]}}], "set exactly one of executor_id and"),
        ([{**RULE, "executor_selector": {"a": "b"}}], "set exactly one of executor_id and"),
        ([{**RULE, "fallback": True}], "executor_rules[0].fallback: Extra inputs"),
        ([{**RULE, "executor_id": " "}], "executor_rules[0].executor_id: String should"),
        (
            [{**RULE, "additional_executors": [{"description": "Spare"}]}],
            "executor_rules[0].additional_executors[0]: set exactly one of",
        ),
        ([RULE, RULE], "executor_rules[1] can never apply: earlier rules already cover federated"),
        (
            [{**RULE, "additional_executors": [{"executor_id": "exec-isolated"}]}],
            "executor_rules[0] names the same executor_id more than once",
        ),
    ],
)
def test_an_error_names_what_is_wrong(rules: Any, message: str) -> None:
    with pytest.raises(ExecutorRulesError) as raised:
        validate_executor_rules(rules)
    assert message in str(raised.value)


def test_an_error_for_others_names_no_executor() -> None:
    text = 'Executor \'exec-b\' is gone; executor exec-c too. {"target_executor_id": "exec-d"}'
    assert without_executor_names(text, ["exec-c"]) == (
        'Executor is gone; executor too. {"target_executor_id": null}'
    )


# ---------------------------------------------------------------------------- the owner


@pytest_asyncio.fixture(params=["sqlite", "postgres"])
async def store(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Any]:
    async with (
        private_database()
        if request.param == "postgres"
        else nullcontext(f"sqlite+aiosqlite:///{tmp_path}/rules.db")
    ) as url:
        engine = create_engine(url)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        factory = create_session_factory(engine)
        async with factory() as session:
            for email in (OWNER, COLLEAGUE):
                await queries.create_user(session, email, email, "!", role="user")
            for executor_id, owner in (
                ("exec-home", OWNER),
                ("exec-isolated", OWNER),
                ("exec-carol", COLLEAGUE),
            ):
                await queries.create_executor(
                    session,
                    executor_id=executor_id,
                    name=executor_id,
                    executor_type="websocket",
                    owner_email=owner,
                    labels={"place": executor_id},
                    config={},
                )
            await queries.create_agent(
                session,
                agent_id="gardener",
                name="Gardener",
                owner_email=OWNER,
                status="active",
                execution={"executor_id": "exec-home", "default_chat_mode": "plan"},
            )
            await session.commit()
        try:
            yield factory
        finally:
            await engine.dispose()


async def manage(
    factory: Any, action: str = "settings_get", *, conversation_id: str | None = None, **extra: Any
) -> dict[str, Any]:
    result = await handle_agent_management_tool(
        tool_name="manage_agents",
        deps=AgentManagementDependencies(
            session_factory=factory, caller_conversation_id=conversation_id
        ),
        user_email=OWNER,
        current_agent_id="manager",
        runtime_access=RuntimeAccessContext(
            user_email=OWNER, agent_id="manager", agent_owner_email=OWNER, agent_type="primary"
        ),
        arguments={"action": action, "agent_id": "gardener", **extra},
        # A person approved it: an agent's change to an agent needs that.
        self_mutation_approved=True,
    )
    return {"error": result.output} if result.is_error else json.loads(result.output)


async def change(factory: Any, rules: Any, **options: Any) -> dict[str, Any]:
    return await manage(factory, "settings_update", settings={"executor_rules": rules}, **options)


async def stored(factory: Any) -> dict[str, Any]:
    async with factory() as session:
        return dict((await queries.get_agent(session, "gardener")).execution)


async def test_an_agent_sets_reads_and_clears_the_rules(store: Any) -> None:
    before = await stored(store)
    rules = [
        {**RULE, "additional_executors": [{"executor_selector": {"place": "exec-home"}}]},
        {
            "when": {"audience": ["shared", "contacts"]},
            "executor_selector": {"place": "exec-isolated"},
        },
    ]
    changed = await change(store, rules)
    assert changed["settings"]["executor"]["executor_rules"] == rules
    assert await stored(store) == {**before, "executor_rules": rules}

    shown = (await manage(store))["settings"]["executor"]
    assert shown["executor_id"] == "exec-home"
    assert shown["executor_rules"] == rules
    states = shown["executor_rule_states"]
    assert [state["audience"] for state in states] == [["federated"], ["shared", "contacts"]]
    assert [
        [(item["executor_id"], item["primary"]) for item in state["executors"]] for state in states
    ] == [[("exec-isolated", True), ("exec-home", False)], [("exec-isolated", True)]]
    # No executor is connected, so none of the rules can run anything now.
    assert [state["usable"] for state in states] == [False, False]
    assert {item["state"] for state in states for item in state["executors"]} == {"offline"}

    # Another setting leaves them alone.
    assert "error" not in await manage(
        store, "settings_update", settings={"executor_id": "exec-isolated"}
    )
    assert (await stored(store))["executor_rules"] == rules

    for nothing in ([], None):
        await change(store, rules)
        cleared = await change(store, nothing)
        assert "executor_rules" not in cleared["settings"]["executor"]
        assert "executor_rules" not in await stored(store)


@pytest.mark.parametrize(
    ("rule", "message"),
    [
        ({**RULE, "executor_id": "exec-carol"}, "executor_rules[0].executor_id: no executor"),
        (
            {
                "when": {"audience": ["shared"]},
                "executor_selector": {"place": "exec-carol"},
            },
            "executor_rules[0].executor_selector: no executor has the labels",
        ),
        (
            {**RULE, "additional_executors": [{"executor_id": "exec-gone"}]},
            "executor_rules[0].additional_executors[0].executor_id: no executor 'exec-gone'",
        ),
        ({"when": {"audience": ["shared"]}}, "exactly one of executor_id and executor_selector"),
    ],
)
async def test_a_wrong_rule_changes_nothing(store: Any, rule: dict[str, Any], message: str) -> None:
    before = await stored(store)
    assert message in (await change(store, [rule]))["error"]
    assert await stored(store) == before


# ------------------------------------------------------------------------- the audience


class Work:
    """Conversations, tasks and schedules, as the controller creates them."""

    def __init__(self, session: Any) -> None:
        self.session = session

    async def chat(self, user: str = OWNER, context_type: str = "web", **context: Any) -> str:
        row = await queries.create_conversation(
            self.session,
            user,
            "gardener",
            context_type,
            context_ref=context.pop("ref", None),
            context_data=context,
        )
        return str(row.conversation_id)

    async def work_for(self, controller: str, kind: str = "agent", **context: Any) -> str:
        """A managed conversation that another one controls."""
        target = await self.chat(context_type="agent_work", ref=controller, **context)
        await queries.create_managed_conversation_link(
            self.session,
            user_email=OWNER,
            controller_agent_id="gardener",
            controller_conversation_id=controller,
            controller_session_id=None,
            target_agent_id="gardener",
            target_conversation_id=target,
            target_session_id=None,
            title="Work",
            kind=kind,
        )
        return target

    async def audience(self, conversation_id: str | None, user: str = OWNER, **more: Any) -> Any:
        return await work_audience(
            self.session, user_email=user, conversation_id=conversation_id, **more
        )


async def test_work_inherits_the_people_it_serves(store: Any) -> None:
    async with store() as session:
        work = Work(session)
        chat = await work.chat()
        assert await work.audience(chat) == frozenset()
        assert await work.audience(await work.work_for(chat)) == frozenset()

        channel = await work.work_for(chat, "channel")
        assert await work.audience(channel) == {"contacts"}
        # A child, and what that child puts to work.
        child = await work.work_for(channel)
        assert await work.audience(child) == {"contacts"}
        assert await work.audience(await work.work_for(child)) == {"contacts"}

        remote = await work.chat(context_type="a2a")
        assert await work.audience(remote) == {"federated"}
        both = await work.work_for(remote, "channel")
        assert await work.audience(both) == {"federated", "contacts"}

        # Work that was started from a document keeps what the server recorded there.
        assert await work.audience(await work.work_for(chat, audience=["contacts"])) == {"contacts"}

        # Two conversations that name each other end the search.
        link = await session.scalar(
            ManagedConversationLink.__table__.select().where(
                ManagedConversationLink.target_conversation_id == channel
            )
        )
        assert link is not None
        await session.execute(
            ManagedConversationLink.__table__.update()
            .where(ManagedConversationLink.target_conversation_id == channel)
            .values(controller_conversation_id=child)
        )
        assert await work.audience(child) == {"contacts"}


async def test_a_client_cannot_choose_the_audience(store: Any) -> None:
    """A conversation's type and context can come from its user."""
    async with store() as session:
        work = Work(session)
        channel = await work.work_for(await work.chat(), "channel")
        task = await queries.create_task(
            session, created_by=OWNER, agent_id="gardener", title="T", source_type="agent"
        )
        task.result_data = {"audience": ["contacts"]}
        await session.flush()
        for pretence in (
            {"context_type": "a2a"},
            {"context_type": "task", "ref": task.task_id},
            {"context_type": "agent_work", "ref": channel, "audience": ["contacts"]},
            {"managed_conversation_kind": "channel", "audience": ["federated"]},
        ):
            mine = await work.chat(COLLEAGUE, **pretence)
            assert await work.audience(mine, COLLEAGUE) == frozenset(), pretence


async def test_tasks_schedules_and_hooks_carry_the_audience(store: Any) -> None:
    async with store() as session:
        work = Work(session)
        channel = await work.work_for(await work.chat(), "channel")
        task = await queries.create_task(
            session, created_by=OWNER, agent_id="gardener", title="T", source_type="agent"
        )
        task.result_data = with_recorded_audience({"vars": {"a": 1}}, {"contacts", "shared"})
        assert task.result_data == {"vars": {"a": 1}, "audience": ["contacts"]}
        # A result replaces everything but the inputs, so the next attempt knows it too.
        assert task_input_result_data({**task.result_data, "summary": "S"}) == task.result_data
        await session.flush()
        assert await work.audience(None, task_id=task.task_id) == {"contacts"}
        step = await work.chat(context_type="task", ref=task.task_id)
        assert await work.audience(step) == {"contacts"}

        schedule = Schedule(
            schedule_id="schedule-1",
            created_by=OWNER,
            agent_id="gardener",
            name="Weekly",
            cron_expr="0 8 * * 1",
            task_template={"title": "T", "audience": ["federated"]},
        )
        session.add(schedule)
        await session.flush()
        precheck = await work.chat(context_type="task", ref="schedule-1")
        assert await work.audience(precheck) == {"federated"}
        assert recorded_audience(schedule.task_template) == {"federated"}
        assert recorded_audience({"audience": ["friends", "shared", 1]}) == frozenset()

        run = await _hook_run(session, channel)
        assert await work.audience(await work.chat(hook_run_id=run)) == {"contacts"}


async def test_a_schedule_works_for_the_people_of_the_turns_that_make_it(store: Any) -> None:
    triggered: list[Any] = []

    class Clock:
        def wake(self) -> None:
            """Nothing runs here."""

        async def notify_schedule_changed(self, schedule_id: str) -> None:
            """Nobody listens here."""

        async def trigger_now(self, schedule_id: str, **options: Any) -> str:
            triggered.append(options)
            return "task-1"

    async def manage_schedule(audience: Any = (), **arguments: Any) -> None:
        result = await handle_schedule_tool(
            "manage_schedules",
            arguments,
            session_factory=store,
            scheduler=Clock(),
            user_email=OWNER,
            agent_id="gardener",
            audience=audience,
        )
        assert not result.is_error, result.output

    async def create(name: str, audience: Any = ()) -> str:
        fields = {"schedule_type": "interval", "interval_seconds": 3600}
        await manage_schedule(audience, action="create", name=name, **fields)
        async with store() as session:
            return str(
                await session.scalar(select(Schedule.schedule_id).where(Schedule.name == name))
            )

    async def works_for(schedule_id: str) -> Any:
        async with store() as session:
            schedule = await session.get(Schedule, schedule_id)
            return recorded_audience(schedule.task_template)

    own = await create("Mine")
    assert await works_for(own) == frozenset()
    made = await create("Made for them", {"contacts"})
    assert await works_for(made) == {"contacts"}

    # An edit in alice's own chat does not make it her own work.
    await manage_schedule(action="update", schedule_id=made, task_title="Look again")
    assert await works_for(made) == {"contacts"}
    # One in work for others adds them, unless it only pauses the schedule.
    await manage_schedule({"federated"}, action="update", schedule_id=own, enabled=False)
    assert await works_for(own) == frozenset()
    await manage_schedule({"federated"}, action="update", schedule_id=own, name="Theirs")
    assert await works_for(own) == {"federated"}

    await manage_schedule(action="trigger", schedule_id=own)
    await manage_schedule({"contacts"}, action="trigger", schedule_id=own)
    assert triggered == [{}, {"audience": {"contacts"}}]


async def _hook_run(session: Any, conversation_id: str) -> str:
    run_id = f"run-{uuid4().hex}"
    values: dict[str, Any] = {
        "run_id": run_id,
        "owner_email": OWNER,
        "conversation_id": conversation_id,
    }
    for column in AgentHookRunRow.__table__.columns:
        if column.name in values or column.nullable or column.default or column.server_default:
            continue
        kind = column.type.python_type
        values[column.name] = "{}" if kind in {dict, list} else kind() if kind is not str else "x"
    if session.bind.dialect.name == "postgresql":
        await session.execute(text("SET session_replication_role = replica"))
    else:
        await session.execute(text("PRAGMA defer_foreign_keys = ON"))
    session.add(AgentHookRunRow(**values))
    await session.flush()
    return run_id


# ------------------------------------------------------------------------------ the API


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[TestClient]:
    from cryptography.fernet import Fernet

    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("COGNIS_SECRETS_KEY", Fernet.generate_key().decode())
    with TestClient(create_app()) as running:
        yield running


def _seed(client: TestClient, execution: dict[str, Any], scope: str = "owner_executor") -> None:
    async def write() -> None:
        async with client.app.state.session_factory() as session:
            for email in (OWNER, COLLEAGUE):
                await queries.create_user(session, email, email, "!", role="user")
            for executor_id, owner in (
                ("exec-home", OWNER),
                ("exec-isolated", OWNER),
                ("exec-carol", COLLEAGUE),
            ):
                await queries.create_executor(
                    session,
                    executor_id=executor_id,
                    name=executor_id,
                    executor_type="websocket",
                    owner_email=owner,
                    is_default=executor_id == "exec-carol",
                    config={},
                )
            await queries.create_agent(
                session,
                agent_id="gardener",
                name="Gardener",
                owner_email=OWNER,
                status="active",
                execution=execution,
            )
            await queries.create_agent_grant(
                session,
                agent_id="gardener",
                grantee_user_email=COLLEAGUE,
                executor_scope=scope,
                granted_by=OWNER,
            )
            await session.commit()

    assert client.portal is not None
    client.portal.call(write)


def test_only_the_owner_reads_the_rules(client: TestClient) -> None:
    rules = [RULE, {"when": {"audience": ["shared"]}, "executor_id": "exec-isolated"}]
    _seed(client, {"executor_id": "exec-home", "executor_rules": rules})
    owner = _auth_headers(client.app, email=OWNER)
    carol = _auth_headers(client.app, email=COLLEAGUE)
    admin = _auth_headers(client.app, email=OWNER, role="admin")
    for headers in (owner, admin):
        shown = client.get("/api/v1/agents/gardener", headers=headers)
        assert shown.json()["execution"]["executor_rules"] == rules
    for path in ("/api/v1/agents/gardener", "/api/v1/agents"):
        shown = client.get(path, headers=carol)
        assert shown.status_code == 200
        assert "gardener" in shown.text
        assert "executor_rules" not in shown.text and "exec-isolated" not in shown.text
    # What the agent can do for her comes from the rule, without the name of the executor.
    tools = client.get("/api/v1/agents/gardener/effective-tools", headers=carol)
    assert tools.status_code == 200, tools.text
    assert "exec-isolated" not in tools.text and "exec-home" not in tools.text
    refused = client.put(
        "/api/v1/agents/gardener",
        headers=carol,
        json={"execution": {"executor_id": "exec-home", "executor_rules": []}},
    )
    assert refused.status_code in {403, 404}


def test_the_choice_that_a_rule_made_is_not_shown(client: TestClient) -> None:
    _seed(client, {"executor_id": "exec-home", "executor_rules": [RULE]})

    async def talk(source: str) -> str:
        async with client.app.state.session_factory() as session:
            row = await queries.create_conversation(session, COLLEAGUE, "gardener", "web")
            row.active_executor_id, row.active_executor_source = "exec-isolated", source
            await session.commit()
            return str(row.conversation_id)

    assert client.portal is not None
    carol = _auth_headers(client.app, email=COLLEAGUE)
    for source, shown in (("rule:explicit_primary", None), ("explicit_primary", "exec-isolated")):
        conversation_id = client.portal.call(talk, source)
        answer = client.get(f"/api/v1/conversations/{conversation_id}", headers=carol)
        assert answer.status_code == 200, answer.text
        assert answer.json()["active_executor_id"] == shown
        assert ("rule:" in answer.text, "exec-isolated" in answer.text) == (False, bool(shown))


def test_an_edit_keeps_rules_that_it_does_not_name(client: TestClient) -> None:
    _seed(client, {"executor_id": "exec-home", "executor_rules": [RULE]})
    owner = _auth_headers(client.app, email=OWNER)

    def save(execution: Any) -> Any:
        return client.put("/api/v1/agents/gardener", headers=owner, json={"execution": execution})

    kept = save({"executor_id": "exec-isolated"})
    assert kept.json()["execution"] == {"executor_id": "exec-isolated", "executor_rules": [RULE]}
    wrong = save({"executor_id": "exec-home", "executor_rules": [{**RULE, "when": {}}]})
    assert wrong.status_code == 400
    assert "execution.executor_rules[0].when.audience: Field required" in wrong.text
    copy = client.post("/api/v1/agents/gardener/duplicate", headers=owner)
    assert copy.json()["execution"]["executor_rules"] == [RULE]
    removed = save({"executor_id": "exec-home", "executor_rules": []})
    assert "executor_rules" not in removed.json()["execution"]


def test_an_executor_that_a_rule_names_cannot_be_deleted(client: TestClient) -> None:
    _seed(client, {"executor_id": "exec-home", "executor_rules": [RULE]})
    owner = _auth_headers(client.app, email=OWNER, role="admin")
    refused = client.delete("/api/v1/executors/exec-isolated", headers=owner)
    assert refused.status_code == 409, refused.text


def test_an_inference_only_executor_is_refused_for_agents(client: TestClient) -> None:
    _seed(client, {"executor_id": "exec-home"})

    async def serve_inference_only() -> None:
        async with client.app.state.session_factory() as session:
            row = await queries.get_executor_row(session, "exec-isolated")
            row.runtime_metadata = {"capabilities": {"inference_only": True}}
            await session.commit()

    assert client.portal is not None
    client.portal.call(serve_inference_only)
    owner = _auth_headers(client.app, email=OWNER)
    for execution in ({"executor_id": "exec-isolated"}, {"executor_rules": [RULE]}):
        refused = client.put(
            "/api/v1/agents/gardener", headers=owner, json={"execution": execution}
        )
        assert refused.status_code == 400, refused.text
        assert "serves inference only" in refused.text
    created = client.post(
        "/api/v1/agents",
        headers=owner,
        json={
            "agent_id": "helper",
            "name": "Helper",
            "execution": {"executor_id": "exec-isolated"},
        },
    )
    assert created.status_code == 400, created.text
    channel = client.post(
        "/api/v1/channels/accounts",
        headers=owner,
        json={"channel_type": "signal", "agent_id": "gardener", "executor_id": "exec-isolated"},
    )
    assert channel.status_code == 400, channel.text
    assert "serves inference only" in channel.text


def test_an_agent_bound_before_the_mode_change_cannot_be_duplicated(client: TestClient) -> None:
    _seed(client, {"executor_id": "exec-isolated"})

    async def serve_inference_only() -> None:
        async with client.app.state.session_factory() as session:
            row = await queries.get_executor_row(session, "exec-isolated")
            row.runtime_metadata = {"capabilities": {"inference_only": True}}
            await session.commit()

    assert client.portal is not None
    client.portal.call(serve_inference_only)
    owner = _auth_headers(client.app, email=OWNER)

    refused = client.post("/api/v1/agents/gardener/duplicate", headers=owner)
    assert refused.status_code == 400, refused.text
    assert "serves inference only" in refused.text


def test_a_channel_pinned_before_the_mode_change_cannot_be_enabled(client: TestClient) -> None:
    _seed(client, {"executor_id": "exec-home"})

    async def pin_then_switch_mode() -> str:
        async with client.app.state.session_factory() as session:
            account = await queries.create_channel_account(
                session,
                channel_type="telegram",
                display_name="Bot",
                agent_id="gardener",
                user_email=OWNER,
                adapter_location="executor",
                executor_id="exec-isolated",
            )
            account.enabled = False
            row = await queries.get_executor_row(session, "exec-isolated")
            row.runtime_metadata = {"capabilities": {"inference_only": True}}
            await session.commit()
            return str(account.account_id)

    assert client.portal is not None
    account_id = client.portal.call(pin_then_switch_mode)
    owner = _auth_headers(client.app, email=OWNER)
    url = f"/api/v1/channels/accounts/{account_id}"

    refused = client.patch(url, headers=owner, json={"enabled": True})
    assert refused.status_code == 400, refused.text
    assert "serves inference only" in refused.text
    assert client.get(url, headers=owner).json()["enabled"] is False
    renamed = client.patch(url, headers=owner, json={"display_name": "Old bot"})
    assert renamed.status_code == 200, renamed.text


def test_the_persons_own_executors_have_no_rules(client: TestClient) -> None:
    """With ``grantee_executor`` even malformed rules of the owner do not matter."""
    _seed(
        client,
        {"executor_id": "exec-home", "executor_rules": [{"when": {"audience": ["shared"]}}]},
        scope="grantee_executor",
    )
    factory = client.app.state.session_factory
    agent = AgentDefinition(
        agent_id="gardener",
        name="Gardener",
        owner_email=OWNER,
        execution={"executor_id": "exec-home"},
    )
    providers = SimpleNamespace(_session_factory=factory)
    assert client.portal is not None
    chosen = client.portal.call(
        _resolve_eligible_executor_config, providers, agent, COLLEAGUE, ExecutorPolicy()
    )
    assert chosen["executor_id"] == "exec-carol"


def test_malformed_rules_stop_work_for_others_and_nothing_else(client: TestClient) -> None:
    _seed(
        client,
        {"executor_id": "exec-home", "executor_rules": [{"when": {"audience": ["shared"]}}]},
    )
    agent = AgentDefinition(
        agent_id="gardener",
        name="Gardener",
        owner_email=OWNER,
        execution={"executor_id": "exec-home"},
    )
    providers = SimpleNamespace(_session_factory=client.app.state.session_factory)
    assert client.portal is not None
    resolve = client.portal.call
    chosen = resolve(_resolve_eligible_executor_config, providers, agent, OWNER, ExecutorPolicy())
    assert chosen["executor_id"] == "exec-home"
    with pytest.raises(ExecutorRulesInvalid, match="Its owner has to correct them"):
        resolve(_resolve_eligible_executor_config, providers, agent, COLLEAGUE, ExecutorPolicy())
    carol = _auth_headers(client.app, email=COLLEAGUE)
    shown = client.get("/api/v1/agents/gardener/effective-tools", headers=carol)
    assert shown.status_code == 409
    assert shown.json()["error"]["code"] == "executor_configuration_invalid"


def test_tasks_take_the_audience_from_the_turn_that_creates_them(client: TestClient) -> None:
    _seed(client, {"executor_id": "exec-home"})

    async def run() -> list[Any]:
        async with client.app.state.session_factory() as session:
            work = Work(session)
            channel = await work.work_for(await work.chat(), "channel")
            await queries.create_session(
                session, conversation_id=channel, user_email=OWNER, agent_id="gardener"
            )
            session.add(
                Schedule(
                    schedule_id="schedule-1",
                    created_by=OWNER,
                    agent_id="gardener",
                    name="Weekly",
                    cron_expr="0 8 * * 1",
                    task_template={"audience": ["federated"]},
                )
            )
            await session.commit()
        queue = client.app.state.task_queue
        common = {"created_by": OWNER, "agent_id": "gardener", "title": "T"}
        started = await queue.create_draft(
            **common,
            source_type="agent",
            source_ref=channel,
            origin=WorkOrigin(type="chat", id=channel),
        )
        child = await queue.create_draft(**common, source_type="task", source_ref=started.task_id)
        # A person who creates a task through the API names its source himself.
        own = await queue.create_draft(
            **common, source_type="agent", source_ref=channel, origin=WorkOrigin(type="api")
        )
        fired = await queue.create_draft(**common, source_type="scheduler", source_ref="schedule-1")
        async with client.app.state.session_factory() as session:
            (await session.get(Task, started.task_id)).status = "completed"
            await session.commit()
        rerun = (await queue.rerun_task(started.task_id)).task
        assert rerun.task_id != started.task_id
        async with client.app.state.session_factory() as session:
            return [
                recorded_audience((await session.get(Task, task.task_id)).result_data)
                for task in (started, child, own, rerun, fired)
            ]

    assert client.portal is not None
    started, child, own, rerun, fired = client.portal.call(run)
    assert started == child == rerun == {"contacts"}
    assert fired == {"federated"}
    assert own == frozenset()


def test_a_save_in_the_schedule_form_does_not_change_whom_it_works_for(client: TestClient) -> None:
    """The form replaces the whole template, and its user cannot write the audience."""
    _seed(client, {"executor_id": "exec-home"})
    owner = _auth_headers(client.app, email=OWNER)
    created = client.post(
        "/api/v1/schedules",
        headers=owner,
        json={
            "name": "Weekly",
            "schedule_type": "interval",
            "interval_seconds": 3600,
            "agent_id": "gardener",
            "task_template": {"title": "Look", "audience": ["contacts"]},
        },
    )
    assert created.status_code == 201, created.text
    schedule_id = created.json()["schedule_id"]

    async def works_for(audience: list[str] | None = None) -> Any:
        async with client.app.state.session_factory() as session:
            schedule = await session.get(Schedule, schedule_id)
            if audience is not None:
                schedule.task_template = {**schedule.task_template, "audience": audience}
                await session.commit()
            return schedule.task_template["title"], recorded_audience(schedule.task_template)

    assert client.portal is not None
    assert client.portal.call(works_for) == ("Look", frozenset())
    client.portal.call(works_for, ["contacts"])
    for template in ({"title": "Look again"}, {"title": "Look again", "audience": []}):
        saved = client.put(
            f"/api/v1/schedules/{schedule_id}", headers=owner, json={"task_template": template}
        )
        assert saved.status_code == 200, saved.text
        assert client.portal.call(works_for) == ("Look again", {"contacts"})


async def test_the_rules_cannot_change_in_work_for_others(store: Any) -> None:
    async with store() as session:
        work = Work(session)
        chat = await work.chat()
        channel = await work.work_for(chat, "channel")
        await session.commit()
    for settings in (
        {"executor_rules": [RULE]},
        {"executor_rules": []},
    ):
        refused = await manage(store, "settings_update", settings=settings, conversation_id=channel)
        assert "cannot change in a conversation that works for others" in refused["error"]
    assert "error" not in await change(store, [RULE], conversation_id=chat)

    # Nor can they be read there: the agent would tell them to the contact.
    for action, extra in (
        ("get", {}),
        ("settings_get", {}),
        ("settings_update", {"settings": {"executor_id": "exec-home"}}),
        ("update", {"description": "Knows plants"}),
    ):
        there = await manage(store, action, conversation_id=channel, **extra)
        assert "error" not in there
        assert "exec-isolated" not in json.dumps(there), action
    assert (await stored(store))["executor_rules"] == [RULE]
    assert "exec-isolated" in json.dumps(await manage(store, "get", conversation_id=chat))
