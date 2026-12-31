"""Which executor gets the calls of an agent that works for somebody else."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import cognis.api.runtime_support as runtime_support
import cognis.core.executor_recovery as recovery
from cognis.core.task_execution import TaskExecutionFence
from cognis.store.models import Conversation, ManagedConversationLink, Task
from tests.unit.a2a_env import Instance, call, fast_takeover, instance
from tests.unit.executor_rules_env import (
    AUDIENCES,
    DONE,
    Crew,
    run_command,
    script,
)


@pytest.fixture(scope="module", params=["sqlite", "postgres"])
def here(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Instance]:
    with (
        pytest.MonkeyPatch.context() as monkeypatch,
        instance(request.param, tmp_path_factory.mktemp("rules"), monkeypatch) as running,
    ):
        # Nobody waits a quarter of an hour for an executor that is gone.
        monkeypatch.setattr(runtime_support, "EXECUTOR_RECOVERY_WINDOW_SECONDS", 1)
        monkeypatch.setattr(recovery, "EXECUTOR_RECOVERY_WINDOW_SECONDS", 1)
        yield running


def results(here: Instance, text: str = "") -> list[str]:
    """What the model read as the results of the last turn's tools."""
    return here.world.model.requests[-1].tool_results


@pytest.mark.parametrize("audience", AUDIENCES)
async def test_a_rule_sends_the_work_for_its_audience_to_its_executor(
    here: Instance, audience: str
) -> None:
    crew = await Crew.hire(here.one, "home", "isolated")
    here.world.model.answer = script(run_command, DONE)

    # Without a rule, and with one for others, the agent works where it always does.
    await crew.turn(audience)
    others = next(other for other in AUDIENCES if other != audience)
    await crew.set_rules(crew.rule(others, "isolated"))
    await crew.turn(audience)
    assert (crew["home"].ran, crew["isolated"].reached) == (["bash", "bash"], [])

    # The choice that is stored from before the rule does not count any more.
    crew["home"].reached.clear()
    await crew.set_rules(crew.rule(audience, "isolated"))
    await crew.turn(audience)
    assert (crew["home"].reached, crew["isolated"].ran) == ([], ["bash"])
    assert "done by isolated" in results(here)[0]

    # Neither does the rule's own once it is gone.
    crew["isolated"].reached.clear()
    await crew.set_rules()
    await crew.turn(audience)
    assert (crew["home"].ran, crew["isolated"].reached) == (["bash"], [])


@pytest.mark.parametrize("audience", AUDIENCES)
async def test_a_rule_never_falls_back(here: Instance, audience: str) -> None:
    crew = await Crew.hire(here.one, "home", "isolated")
    here.world.model.answer = script(run_command, DONE)
    await crew.set_rules(crew.rule(audience, "isolated"))
    await crew["isolated"].disconnect(here.one)

    outcome = await crew.turn(audience)
    assert outcome["status"] == "failed"
    assert (crew["home"].reached, crew["isolated"].reached) == ([], [])
    if audience == "shared":
        # Carol reads the error. Whose machine is gone is not hers to know.
        [error] = crew.errors
        assert error["error_message"]
        assert crew["isolated"].executor_id not in json.dumps(error)

    await crew["isolated"].connect(here.one)
    assert (await crew.turn(audience))["status"] == "completed"
    assert (crew["home"].reached, crew["isolated"].ran) == ([], ["bash"])


@pytest.mark.parametrize("audience", AUDIENCES)
async def test_a_malformed_rule_stops_the_turn(here: Instance, audience: str) -> None:
    crew = await Crew.hire(here.one, "home", "isolated")
    here.world.model.answer = script(run_command, DONE)
    broken = {**crew.rule(audience, "isolated"), "executor_selector": {"place": "anywhere"}}
    await crew.set_rules(broken)
    asked = len(here.world.model.requests)

    outcome = await crew.turn(audience)
    assert outcome["status"] == "failed"
    [error] = crew.errors
    assert error["error_code"] == "executor_configuration_invalid"
    assert "executor rules of this agent are not valid" in error["error_message"]
    # Only the owner reads what is wrong with them.
    assert ("executor_rules[0]" in error["error_message"]) == (audience != "shared")
    assert (crew["home"].reached, crew["isolated"].reached) == ([], [])
    assert len(here.world.model.requests) == asked


@pytest.mark.parametrize("audience", AUDIENCES)
async def test_the_normal_executors_cannot_be_named_or_switched_to(
    here: Instance, audience: str
) -> None:
    crew = await Crew.hire(here.one, "home", "isolated", "spare")
    home = crew["home"].executor_id
    here.world.model.answer = script(
        run_command(target_executor=home),
        call("switch_executor", executor_id=home, reason="I like it there"),
        run_command,
        DONE,
    )
    await crew.set_rules(crew.rule(audience, "isolated", "spare"))
    await crew.turn(audience)

    named, switched, ran = results(here)
    assert crew["home"].reached == []
    assert "done by" not in named and "done by isolated" in ran
    # The next turn does not follow the switch either.
    [conversation] = await here.one.rows(
        Conversation, Conversation.conversation_id == crew.conversations[audience]
    )
    assert conversation.active_executor_id == crew["isolated"].executor_id
    assert crew["spare"].ran == []
    assert '"ok"' not in switched


@pytest.mark.parametrize("audience", AUDIENCES)
@pytest.mark.parametrize("moment", ["between calls", "before the send", "at the send"])
async def test_a_rule_that_changes_during_a_turn_counts_at_once(
    here: Instance, monkeypatch: pytest.MonkeyPatch, audience: str, moment: str
) -> None:
    crew = await Crew.hire(here.one, "home", "isolated", "other")
    await crew.set_rules(crew.rule(audience, "isolated"))
    change = crew.set_rules(crew.rule(audience, "other"))
    changed = False
    router = here.one.app.state.tool_router
    execute = router.execute

    async def slow(*arguments: Any, **options: Any) -> Any:
        """The owner edits the rules while the second call is on its way."""
        nonlocal changed
        if arguments[0].name == "bash" and crew["isolated"].ran and not changed:
            changed = True
            await change
        return await execute(*arguments, **options)

    def answer(request: Any) -> Any:
        async def stream() -> Any:
            nonlocal changed
            if len(request.tool_results) == 1 and moment == "between calls" and not changed:
                changed = True
                await change
            yield run_command() if len(request.tool_results) < 2 else DONE

        return stream()

    if moment == "before the send":
        monkeypatch.setattr(router, "execute", slow)
    if moment == "at the send":
        crew.edit_at_send(monkeypatch, lambda: change, after=1)
    here.world.model.answer = answer
    await crew.turn(audience)
    first, second = results(here)
    assert "done by isolated" in first
    assert "done by" not in second
    if moment != "between calls":
        assert "The tool was not executed." in second
    assert crew["isolated"].ran == ["bash"]
    assert crew["home"].reached == crew["other"].reached == []

    here.world.model.answer = script(run_command, DONE)
    await crew.turn(audience)
    assert (crew["isolated"].ran, crew["other"].ran) == (["bash"], ["bash"])
    assert crew["home"].reached == []


@pytest.mark.parametrize("audience", AUDIENCES)
@pytest.mark.parametrize("moment", ["between calls", "at the send"])
async def test_a_rule_that_breaks_during_a_turn_stops_it(
    here: Instance, monkeypatch: pytest.MonkeyPatch, audience: str, moment: str
) -> None:
    crew = await Crew.hire(here.one, "home", "isolated")
    await crew.set_rules(crew.rule(audience, "isolated"))
    broken = {"when": {"audience": [audience]}}
    if moment == "at the send":
        crew.edit_at_send(monkeypatch, lambda: crew.set_rules(broken), after=1)

    def answer(request: Any) -> Any:
        async def stream() -> Any:
            if len(request.tool_results) == 1 and moment == "between calls":
                await crew.set_rules(broken)
            yield run_command() if len(request.tool_results) < 3 else DONE

        return stream()

    here.world.model.answer = answer
    assert (await crew.turn(audience))["status"] == "failed"
    [error] = crew.errors
    assert error["error_code"] == "executor_configuration_invalid"
    assert (crew["home"].reached, crew["isolated"].ran) == ([], ["bash"])


@pytest.mark.parametrize("audience", AUDIENCES)
@pytest.mark.parametrize("edited", ["never", "before the retry", "at the retry"])
async def test_a_reconnect_sends_again_only_what_the_rule_still_allows(
    here: Instance, monkeypatch: pytest.MonkeyPatch, audience: str, edited: str
) -> None:
    monkeypatch.setattr(recovery, "EXECUTOR_RECOVERY_WINDOW_SECONDS", 30)
    crew = await Crew.hire(here.one, "home", "isolated", "other")
    await crew.set_rules(crew.rule(audience, "isolated"))
    here.world.model.answer = script(call("read", file_path="/work/notes.txt"), DONE)
    crew["isolated"].busy = threading.Event()
    conversation_id = await crew.begin(audience)
    assert await asyncio.to_thread(crew["isolated"].running.wait, 40)

    # The connection breaks before the answer. Reading again is safe, so it is sent again.
    await crew["isolated"].disconnect(here.one)
    crew["isolated"].busy.set()
    if edited == "before the retry":
        await crew.set_rules(crew.rule(audience, "other"))
    elif edited == "at the retry":
        crew.edit_at_send(
            monkeypatch, lambda: crew.set_rules(crew.rule(audience, "other")), after=1
        )
    await crew["isolated"].connect(here.one)
    await crew.ended(conversation_id)
    assert crew["isolated"].ran == (["read"] * (2 if edited == "never" else 1)), print(
        *results(here), sep="\n"
    )
    assert crew["home"].reached == crew["other"].reached == []
    # The first attempt may have run, so nobody says that it did not.
    assert "The tool was not executed." not in results(here)[0]
    assert "nothing was sent" not in results(here)[0]


@pytest.mark.parametrize("audience", AUDIENCES)
async def test_nothing_else_reaches_an_executor_outside_the_rule(
    here: Instance, audience: str
) -> None:
    """Programs, files, background commands and skill files go where commands go."""
    crew = await Crew.hire(here.one, "home", "isolated", "other")
    skill_id = await crew.add_skill()
    others = [
        call("python_execute", description="Add", code="print(1 + 1)"),
        call("read", file_path="/work/notes.txt"),
        call("bash_output", shell_id="shell_1"),
        call("artifact_save", file_path="/work/a.txt", source_artifact_id=f"art_{'0' * 32}"),
    ]
    if audience == "contacts":
        # Alice's own skill. The others do not get it.
        others.append(call("skill_load", skill_id=skill_id))
    await crew.set_rules(crew.rule(audience, "isolated"))
    here.world.model.answer = script(run_command, *others, DONE)
    await crew.turn(audience)
    assert crew["home"].reached == crew["other"].reached == []
    reached = [method for method, _ in crew["isolated"].reached]
    assert {"bash", "python_execute", "read"} <= set(crew["isolated"].ran), print(
        *results(here), sep="\n"
    )
    assert ("skill.assets.prepare" in reached) == (audience == "contacts"), results(here)

    # The owner takes the executor away after the first command of the next turn.
    crew["isolated"].reached.clear()
    taken = False

    def answer(request: Any) -> Any:
        async def stream() -> Any:
            nonlocal taken
            step = len(request.tool_results)
            if step == 1 and not taken:
                taken = True
                await crew.set_rules(crew.rule(audience, "other"))
            yield [run_command(), *others, DONE][min(step, len(others) + 1)]

        return stream()

    here.world.model.answer = answer
    await crew.turn(audience, "And again?")
    assert taken
    assert [params["tool_name"] for _, params in crew["isolated"].reached] == ["bash"]
    assert crew["home"].reached == crew["other"].reached == []


async def test_the_agents_that_a_channel_puts_to_work_stay_with_its_audience(
    here: Instance,
) -> None:
    """They run as the owner in conversations of their own, each agent with its own rules."""
    crew = await Crew.hire(here.one, "home", "isolated")
    helper = await Crew.hire(here.one, "home", "isolated")
    await helper.set_rules(helper.rule("contacts", "isolated"))

    def answer(request: Any) -> Any:
        conversation = str(request.messages)

        async def stream() -> Any:
            if request.tool_results:
                yield DONE
            elif "for me" in conversation and "agent_conversation_create" not in conversation:
                yield run_command()
            else:
                await crew.bind_channel_turn()
                yield call(
                    "agent_conversation_create",
                    agent_id=helper.agent_id,
                    title="A look",
                    initial_message="Look at the host for me",
                )

        return stream()

    here.world.model.answer = answer
    channel = await crew.begin("contacts")
    await crew.ended(channel)
    links = await here.one.rows(
        ManagedConversationLink, ManagedConversationLink.controller_conversation_id == channel
    )
    assert len(links) == 1, print(*results(here), sep="\n")
    await helper.ended(links[0].target_conversation_id)
    assert helper["home"].reached == []
    assert helper["isolated"].ran == ["bash"]

    # The same helper, asked by alice herself, works where it always does.
    here.world.model.answer = script(run_command, DONE)
    await helper.turn("owner")
    assert helper["home"].ran == ["bash"]


@pytest.mark.parametrize("audience", ["shared", "contacts"])
async def test_a_delegated_child_stays_with_the_audience(here: Instance, audience: str) -> None:
    crew = await Crew.hire(here.one, "home", "isolated")
    await crew.set_rules(crew.rule(audience, "isolated"))

    def answer(request: Any) -> Any:
        child = "Look at the host for me" in str(request.messages[-1:]) or (
            "delegate" not in request.tools
        )
        if child:
            return [DONE if request.tool_results else run_command()]
        if request.tool_results:
            return [DONE]
        return [
            call(
                "delegate",
                agent_id="system:explore",
                task="Look at the host for me",
                expected_output="Its name",
            )
        ]

    here.world.model.answer = answer
    await crew.turn(audience)
    assert crew["home"].reached == []
    assert crew["isolated"].ran == ["bash"], results(here)


@pytest.mark.parametrize("audience", AUDIENCES)
async def test_a_task_stays_with_the_audience(here: Instance, audience: str) -> None:
    crew = await Crew.hire(here.one, "home", "isolated")
    await crew.set_rules(crew.rule(audience, "isolated"))
    here.world.model.answer = script(DONE)
    await crew.turn(audience)
    here.world.model.answer = script(
        run_command, call("step_complete", output={"summary": "It is a host."}), DONE
    )
    task = await crew.submit_task(audience)
    row = await crew.finished(task.task_id)
    assert crew["home"].reached == []
    assert crew["isolated"].ran[:1] == ["bash"], (row.status, results(here))


async def test_a_task_records_that_a_refused_call_was_not_sent(
    here: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise a crash now would leave a call that may have run."""
    crew = await Crew.hire(here.one, "home", "isolated", "other")
    await crew.set_rules(crew.rule("contacts", "isolated"))
    here.world.model.answer = script(DONE)
    await crew.turn("contacts")
    crew.edit_at_send(monkeypatch, lambda: crew.set_rules(crew.rule("contacts", "other")), after=0)
    stored: list[tuple[str, str | None]] = []
    write = TaskExecutionFence.bind_tool_dispatch

    async def observed(fence: Any, call_id: str, *arguments: Any, **options: Any) -> None:
        await write(fence, call_id, *arguments, **options)
        [row] = await here.one.rows(Task, Task.task_id == fence.claim.task_id)
        stored.extend(
            (item["dispatch_state"], item["executor_id"])
            for batch in row.result_data["execution_recovery"].values()
            for item in batch["tool_calls"]
            if item["call_id"] == call_id
        )

    monkeypatch.setattr(TaskExecutionFence, "bind_tool_dispatch", observed)
    here.world.model.answer = script(
        run_command, call("step_complete", output={"summary": "No idea."}), DONE
    )
    task = await crew.submit_task("contacts")
    await crew.finished(task.task_id)
    assert stored == [("dispatching", crew["isolated"].executor_id), ("not_sent", None)]
    assert [machine.ran for machine in crew.machines.values()] == [[], [], []]


async def test_the_owners_own_work_is_not_affected(here: Instance) -> None:
    crew = await Crew.hire(here.one, "home", "isolated")
    await crew.set_rules(
        {
            "when": {"audience": list(AUDIENCES)},
            "executor_selector": {"place": crew["isolated"].executor_id},
        }
    )
    here.world.model.answer = script(run_command, DONE)
    await crew.turn("owner")
    assert (crew["home"].ran, crew["isolated"].reached) == (["bash"], [])
    # The combined rule sends every audience to the executors with the label.
    for audience in AUDIENCES:
        await crew.turn(audience)
    assert (crew["home"].ran, crew["isolated"].ran) == (["bash"], ["bash"] * 3)


@pytest.fixture(params=["sqlite", "postgres"])
def crashing(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Instance]:
    fast_takeover(monkeypatch)
    with instance(request.param, tmp_path, monkeypatch) as running:
        yield running


@pytest.mark.parametrize("audience", AUDIENCES)
@pytest.mark.parametrize("edited", [False, True])
async def test_recovery_stays_with_the_rule(
    crashing: Instance, audience: str, edited: bool
) -> None:
    here = crashing
    crew = await Crew.hire(here.one, "home", "isolated", "other")
    await crew.set_rules(crew.rule(audience, "isolated"))
    here.world.model.answer = script(run_command, DONE)
    crew["isolated"].busy = threading.Event()
    conversation_id = await crew.begin(audience)
    assert await asyncio.to_thread(crew["isolated"].running.wait, 40)
    await here.one.crash()
    crew["isolated"].busy.set()
    await here.take_over()
    if edited:
        await crew.set_rules(crew.rule(audience, "other"), controller=here.two)
    for machine in crew.machines.values():
        await machine.connect(here.two)

    await crew.ended(conversation_id, controller=here.two)
    assert crew["home"].reached == []
    if not edited:
        assert crew["other"].reached == []
    else:
        # Nothing new reaches the executor that the owner took out.
        assert crew["isolated"].ran == ["bash"]
