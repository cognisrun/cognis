# ruff: noqa: F811
"""Enabled idle hooks of an agent run together in one fork; apps bring hooks."""

from __future__ import annotations

import importlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from pydantic import ValidationError
from sqlalchemy import inspect, select

from cognis.core.hook_composition import (
    COMBINED_HOOK_ID,
    COMBINED_PROMPT_BUDGET,
    HookPart,
    compose,
)
from cognis.core.hook_evidence import hook_envelope
from cognis.core.hooks import HookError, manage_hooks
from cognis.core.packages.manifest import PackageHookSpec, bundled_packages
from cognis.core.session_cache import INTARIS_EVENT_DATA_MAX_CHARS
from cognis.models.hooks import HookDefinition
from cognis.store.models import (
    AgentHookAssignmentRow,
    AgentHookRunRow,
    Conversation,
    PackageConfigurationRow,
    PackageVersionRow,
    Session,
)
from tests.unit.test_agent_hooks import (  # noqa: F401
    assign,
    conversation,
    factory,
    learning_events,
    runtime,
    session,
)

OWNER = "owner@hooks.test"
JOURNAL_HOOK = "app:cognis.journal:capture"


async def runs(factory):
    async with factory() as db:
        return list(await db.scalars(select(AgentHookRunRow).order_by(AgentHookRunRow.hook_id)))


async def runs_of(factory, hook_id):
    async with factory() as db:
        return (await manage_hooks(db, owner=OWNER, action="hook_runs_list", hook_id=hook_id))[
            "items"
        ]


async def set_enabled(factory, hook_id, enabled):
    async with factory() as db:
        await manage_hooks(
            db,
            owner=OWNER,
            action="hook_assignments_put",
            agent_id="agent-hooks",
            assignment={"hook_id": hook_id, "enabled": enabled, "parameters": {}},
        )
        await db.commit()


async def quiet_for(factory, minutes):
    async with factory() as db:
        source = await db.get(Conversation, "conv-hooks")
        source.last_message_at = datetime.now(UTC) - timedelta(minutes=minutes)
        await db.commit()


async def install_journal(factory, owner=OWNER, status="active"):
    journal = bundled_packages()["cognis.journal"]
    now = datetime.now(UTC)
    async with factory() as db:
        if await db.get(PackageVersionRow, ("cognis.journal", journal.manifest.version)) is None:
            db.add(
                PackageVersionRow(
                    package_id="cognis.journal",
                    version=journal.manifest.version,
                    source="bundled",
                    manifest=journal.raw,
                    content_hash=journal.content_hash,
                    created_at=now,
                )
            )
        db.add(
            PackageConfigurationRow(
                configuration_id=f"pcfg_{owner.split('@')[0]}",
                package_id="cognis.journal",
                package_version=journal.manifest.version,
                owner_email=owner,
                title="Journal",
                config={},
                status=status,
                created_at=now,
                updated_at=now,
            )
        )
        await db.commit()


@pytest.mark.asyncio
async def test_enabled_idle_hooks_run_once_together_in_one_fork(factory):
    await assign(factory, hook_id="system:memory-consolidation")
    await assign(factory, hook_id="system:self-improvement")
    service = runtime(factory)
    service.providers.guardrails.streams["session-hooks"] = learning_events("read")
    await service.scan()
    service.session_manager.fork_into_new_conversation.assert_awaited_once()
    service.scheduler.submit_turn.assert_awaited_once()
    prompt = service.scheduler.submit_turn.await_args.args[1]
    assert "## Consolidate useful memories" in prompt
    assert "## Learn reusable skills" in prompt
    assert "Several hooks run together in this one pass" in prompt
    (run,) = await runs(factory)
    assert run.hook_id == COMBINED_HOOK_ID
    assert run.status == "running"
    # A combined run waits for its slowest part and gets the parts' time together.
    assert run.configuration["idle_seconds"] == 1500
    assert run.configuration["timeout_seconds"] == 1200
    for part in ("system:memory-consolidation", "system:self-improvement"):
        (listed,) = await runs_of(factory, part)
        assert listed["run_id"] == run.run_id
        assert listed["parts"] == ["system:memory-consolidation", "system:self-improvement"]


@pytest.mark.asyncio
async def test_a_part_whose_condition_fails_is_left_out_of_the_pass(factory):
    await assign(factory, hook_id="system:memory-consolidation")
    await assign(factory, hook_id="system:self-improvement")
    service = runtime(factory)
    # A chat without tool calls: only the ungated memory part applies.
    service.providers.guardrails.streams["session-hooks"] = learning_events("chat")
    await service.scan()
    prompt = service.scheduler.submit_turn.await_args.args[1]
    assert "## Consolidate useful memories" in prompt
    assert "Learn reusable skills" not in prompt
    (run,) = await runs(factory)
    assert run.hook_id == COMBINED_HOOK_ID
    assert await runs_of(factory, "system:self-improvement") == []
    assert [item["parts"] for item in await runs_of(factory, "system:memory-consolidation")] == [
        ["system:memory-consolidation"]
    ]
    # The left-out part counts as handled for this quiet period; it does not run alone.
    await service.scan()
    assert [row.hook_id for row in await runs(factory)] == [COMBINED_HOOK_ID]


@pytest.mark.asyncio
async def test_a_hook_set_to_run_on_its_own_keeps_its_own_run(factory):
    await assign(factory, hook_id="system:memory-consolidation", run_separately=True)
    await assign(factory, hook_id="system:self-improvement")
    service = runtime(factory)
    service.providers.guardrails.streams["session-hooks"] = learning_events("read")
    await service.scan()
    assert [row.hook_id for row in await runs(factory)] == [
        "system:memory-consolidation",
        "system:self-improvement",
    ]


@pytest.mark.asyncio
async def test_the_pass_starts_when_its_slowest_part_is_due(factory):
    await assign(
        factory,
        {
            "name": "Quick notes",
            "trigger": "conversation_idle",
            "mode": "fork",
            "idle_seconds": 60,
            "prompt": "Write quick notes.",
        },
    )
    await assign(factory, hook_id="system:memory-consolidation")
    service = runtime(factory)
    await quiet_for(factory, 10)
    await service.scan()
    assert await runs(factory) == []
    service.scheduler.submit_turn.assert_not_awaited()
    await quiet_for(factory, 30)
    await service.scan()
    (run,) = await runs(factory)
    assert run.hook_id == COMBINED_HOOK_ID
    prompt = service.scheduler.submit_turn.await_args.args[1]
    assert "## Quick notes" in prompt and "## Consolidate useful memories" in prompt


@pytest.mark.asyncio
async def test_disabling_a_part_before_dispatch_skips_the_pinned_pass(factory):
    await assign(factory, hook_id="system:memory-consolidation")
    await assign(factory, hook_id="system:self-improvement")
    service = runtime(factory)
    service.providers.guardrails.streams["session-hooks"] = learning_events("read")
    # Matching pins the pass; this runtime is not started, so nothing dispatches yet.
    await service._match_idle("conv-hooks")
    (run,) = await runs(factory)
    assert (run.hook_id, run.status) == (COMBINED_HOOK_ID, "pending")
    await set_enabled(factory, "system:memory-consolidation", False)
    await service.scan()
    service.scheduler.submit_turn.assert_not_awaited()
    assert [(row.hook_id, row.status) for row in await runs(factory)] == [
        (COMBINED_HOOK_ID, "skipped")
    ]


@pytest.mark.asyncio
async def test_a_part_that_already_ran_alone_is_not_grouped_again(factory):
    await assign(factory, hook_id="system:memory-consolidation")
    await assign(factory, hook_id="system:self-improvement")
    async with factory() as db:
        db.add(
            AgentHookRunRow(
                run_id="manual-memory",
                hook_id="system:memory-consolidation",
                hook_revision=1,
                owner_email=OWNER,
                agent_id="agent-hooks",
                conversation_id="conv-hooks",
                source_session_id="session-hooks",
                occurrence="idle:fixture-turn",
                configuration={"mode": "fork", "action": "prompt", "_manual": True},
                status="completed",
                finished_at=datetime.now(UTC),
            )
        )
        await db.commit()
    service = runtime(factory)
    service.providers.guardrails.streams["session-hooks"] = learning_events("read")
    await service.scan()
    assert [row.hook_id for row in await runs(factory)] == [
        "system:memory-consolidation",
        "system:self-improvement",
    ]
    prompt = service.scheduler.submit_turn.await_args.args[1]
    assert "Several hooks run together" not in prompt


@pytest.mark.asyncio
async def test_an_apps_hook_exists_for_whoever_set_the_app_up(factory):
    async with factory() as db:
        with pytest.raises(HookError, match="Hook not found"):
            await manage_hooks(db, owner=OWNER, action="hooks_get", hook_id=JOURNAL_HOOK)
    await install_journal(factory)
    await install_journal(factory, owner="other@hooks.test", status="removed")
    async with factory() as db:
        listed = {
            item["hook_id"]: item
            for item in (await manage_hooks(db, owner=OWNER, action="hooks_list"))["items"]
        }
        hook = listed[JOURNAL_HOOK]
        assert (hook["package_id"], hook["bundled"], hook["combinable"]) == (
            "cognis.journal",
            False,
            True,
        )
        assert hook["package_version"] == bundled_packages()["cognis.journal"].manifest.version
        assert listed["system:memory-consolidation"]["package_id"] is None
        with pytest.raises(HookError, match="read-only"):
            await manage_hooks(
                db,
                owner=OWNER,
                action="hooks_update",
                hook_id=JOURNAL_HOOK,
                definition={**hook, "name": "Changed"},
                expected_revision=1,
            )
        other = (await manage_hooks(db, owner="other@hooks.test", action="hooks_list"))["items"]
        assert JOURNAL_HOOK not in {item["hook_id"] for item in other}
        detail = await manage_hooks(db, owner=OWNER, action="hooks_get", hook_id=JOURNAL_HOOK)
        assert detail == hook


@pytest.mark.asyncio
async def test_removing_the_app_stops_a_pass_already_pinned_with_its_hook(factory):
    await install_journal(factory)
    await assign(factory, hook_id=JOURNAL_HOOK)
    await assign(factory, hook_id="system:memory-consolidation")
    service = runtime(factory)
    await service._match_idle("conv-hooks")
    (run,) = await runs(factory)
    assert (run.hook_id, run.status) == (COMBINED_HOOK_ID, "pending")
    async with factory() as db:
        (await db.get(PackageConfigurationRow, "pcfg_owner")).status = "removed"
        await db.commit()
    await service.scan()
    service.scheduler.submit_turn.assert_not_awaited()
    assert [(row.hook_id, row.status) for row in await runs(factory)] == [
        (COMBINED_HOOK_ID, "skipped")
    ]
    # History of the removed app's hook stays readable.
    assert [item["run_id"] for item in await runs_of(factory, JOURNAL_HOOK)] == [run.run_id]


@pytest.mark.asyncio
async def test_a_pass_planned_before_another_commits_does_not_repeat_its_hooks(factory):
    await assign(factory, hook_id="system:memory-consolidation")
    await assign(factory, hook_id="system:self-improvement")
    service = runtime(factory)
    service.providers.guardrails.streams["session-hooks"] = learning_events("read")
    await service._match_idle("conv-hooks")
    (combined,) = await runs(factory)
    assert combined.hook_id == COMBINED_HOOK_ID
    # A second matcher grouped the hooks before the combined pass was committed, and
    # meanwhile one of them was set to run on its own.
    async with factory() as db:
        row = await db.get(AgentHookAssignmentRow, ("agent-hooks", "system:memory-consolidation"))
        row.run_separately = True
        await db.commit()
    planned = service._idle_units

    async def stale(db, conversation_id, occurrence, parts):
        units, _ = await planned(db, conversation_id, "idle:not-yet-run", parts)
        return units, []

    service._idle_units = stale
    await service._match_idle("conv-hooks")
    assert [row.hook_id for row in await runs(factory)] == [COMBINED_HOOK_ID]


@pytest.mark.asyncio
async def test_parts_that_need_unreadable_history_wait_while_the_others_run(factory):
    await assign(factory, hook_id="system:memory-consolidation")
    await assign(factory, hook_id="system:self-improvement")
    service = runtime(factory)
    service.providers.guardrails.streams["session-hooks"] = learning_events("read")
    read_events = service.providers.guardrails.read_events.side_effect
    service.providers.guardrails.read_events.side_effect = RuntimeError("history unavailable")
    await service._match_idle("conv-hooks")
    (combined,) = await runs(factory)
    # The pass holds only what it ran, so it covers nothing of the waiting part.
    assert combined.configuration["_parts"] == [
        {"hook_id": "system:memory-consolidation", "revision": 1, "included": True}
    ]
    service.providers.guardrails.read_events.side_effect = read_events
    await service._match_idle("conv-hooks")
    assert [row.hook_id for row in await runs(factory)] == [
        COMBINED_HOOK_ID,
        "system:self-improvement",
    ]


@pytest.mark.asyncio
async def test_one_parts_unreadable_history_does_not_hold_back_another_reader(factory):
    await assign(factory, hook_id="system:self-improvement")
    service = runtime(factory)
    stream = service.providers.guardrails.streams["session-hooks"] = learning_events("read")
    await match_idle(service, "idle:turn-learning")
    async with factory() as db:
        (first,) = (await db.scalars(select(AgentHookRunRow))).all()
        first.status, first.finished_at = "completed", datetime.now(UTC)
        await db.commit()
    await assign(
        factory,
        {
            "name": "Docs after work",
            "trigger": "conversation_idle",
            "mode": "fork",
            "condition": "{{ work.successful_tool_calls > 0 }}",
            "prompt": "Update the docs.",
        },
    )
    stream.extend(
        [
            {"seq": len(stream) + 1, "type": "user_message", "data": {"turn_id": "more"}},
            {
                "seq": len(stream) + 2,
                "type": "tool_result",
                "data": {"turn_id": "more", "call_id": "more-call", "is_error": False},
            },
        ]
    )
    read_events = service.providers.guardrails.read_events.side_effect

    async def full_history_fails(session_id, after_seq=0, **kwargs):
        # The new hook has no earlier run and must read all history, which fails.
        if after_seq == 0 and kwargs.get("seqs") is None:
            raise RuntimeError("too much history")
        return await read_events(session_id, after_seq=after_seq, **kwargs)

    service.providers.guardrails.read_events.side_effect = full_history_fails
    await match_idle(service, "idle:more")
    (later,) = [row for row in await runs(factory) if row.occurrence == "idle:more"]
    assert later.hook_id == COMBINED_HOOK_ID
    assert later.configuration["_parts"] == [
        {"hook_id": "system:self-improvement", "revision": 1, "included": True}
    ]


@pytest.mark.asyncio
async def test_a_part_that_renders_to_nothing_is_not_counted_as_run(factory):
    await assign(factory, hook_id="system:memory-consolidation")
    blank = await assign(
        factory,
        {
            "name": "Only a comment",
            "trigger": "conversation_idle",
            "mode": "fork",
            "prompt": "{# nothing to do #}",
        },
    )
    service = runtime(factory)
    await service._match_idle("conv-hooks")
    (combined,) = await runs(factory)
    parts = {part["hook_id"]: part["included"] for part in combined.configuration["_parts"]}
    assert parts == {"system:memory-consolidation": True, blank: False}
    assert "Only a comment" not in combined.configuration["name"]


@pytest.mark.asyncio
async def test_long_templates_that_render_short_still_run_together(factory):
    # A long template comment disappears on rendering; only what is sent is budgeted.
    await assign(
        factory,
        {
            "name": "Annotated",
            "trigger": "conversation_idle",
            "mode": "fork",
            "prompt": "{# " + "\U0001f600" * 17000 + " #}Keep notes.",
        },
    )
    await assign(factory, hook_id="system:memory-consolidation")
    await assign(factory, hook_id="system:self-improvement")
    service = runtime(factory)
    service.providers.guardrails.streams["session-hooks"] = learning_events("read")
    await service._match_idle("conv-hooks")
    (combined,) = await runs(factory)
    assert [part["included"] for part in combined.configuration["_parts"]] == [True] * 3


def test_the_largest_single_part_fits_the_combined_budget():
    # The most a valid hook can grow: control characters escape sixfold in JSON.
    definition = HookDefinition(
        name="\x01" * 120,
        trigger="conversation_idle",
        mode="fork",
        prompt="x",
    )
    part = HookPart("hook_large", definition, 1, SimpleNamespace(run_separately=False))
    combined = compose([part], ["\x01" * 32000], 1500)
    enveloped = hook_envelope(
        name=combined.name,
        hook_id=COMBINED_HOOK_ID,
        run_id="hrun_" + "0" * 64,
        prompt=combined.prompt,
    )
    assert len(json.dumps(enveloped)) <= COMBINED_PROMPT_BUDGET


@pytest.mark.asyncio
async def test_parts_with_long_instructions_still_run_together(factory):
    for name in ("First long", "Second long"):
        await assign(
            factory,
            {
                "name": name,
                "trigger": "conversation_idle",
                "mode": "fork",
                # Each is valid alone; together they exceed one authored hook's limit.
                "prompt": name + " " + "x" * 31000,
            },
        )
    service = runtime(factory)
    await service.scan()
    (combined,) = await runs(factory)
    assert (combined.hook_id, combined.status) == (COMBINED_HOOK_ID, "running")
    prompt = service.scheduler.submit_turn.await_args.args[1]
    assert "## First long" in prompt and "## Second long" in prompt


@pytest.mark.asyncio
async def test_the_run_keeps_templates_and_intaris_keeps_what_they_rendered(factory):
    await assign(
        factory,
        {
            "name": "Echo",
            "trigger": "conversation_idle",
            "mode": "fork",
            "prompt": "Last said: {{ last_user_message }}",
        },
    )
    await assign(factory, hook_id="system:memory-consolidation")
    service = runtime(factory)
    service.providers.guardrails.streams["session-hooks"] = [
        {
            "seq": 1,
            "type": "user_message",
            "data": {"turn_id": "fixture-turn", "content": "Synthetic-Token-42"},
        }
    ]
    await service._match_idle("conv-hooks")
    (run,) = await runs(factory)
    assert "Last said: {{ last_user_message }}" in run.configuration["prompt"]
    assert "Synthetic-Token-42" not in str(run.configuration)
    (snapshot,) = [
        event
        for event in service.providers.guardrails.streams["session-hooks"]
        if event["data"].get("event") == "hook_snapshot"
    ]
    assert "Last said: Synthetic-Token-42" in snapshot["data"]["input"]["prompt"]


@pytest.mark.asyncio
async def test_hook_command_on_a_part_reports_its_combined_pass(factory):
    await assign(factory, hook_id="system:memory-consolidation")
    await assign(factory, hook_id="system:self-improvement")
    service = runtime(factory)
    service.providers.guardrails.streams["session-hooks"] = learning_events("read")
    await service._match_idle("conv-hooks")
    (combined,) = await runs(factory)
    # The other part is turned off; asking for one part must not revive it.
    await set_enabled(factory, "system:self-improvement", False)
    run = await service.run_manual(conversation(), session(), OWNER, "system:memory-consolidation")
    assert run.run_id == combined.run_id
    assert [row.hook_id for row in await runs(factory)] == [COMBINED_HOOK_ID]
    assert "_manual" not in (await runs(factory))[0].configuration
    await service.scan()
    service.scheduler.submit_turn.assert_not_awaited()
    # The skipped pass never ran it, so asking again runs the hook alone.
    again = await service.run_manual(
        conversation(), session(), OWNER, "system:memory-consolidation"
    )
    assert (again.hook_id, again.occurrence) == (
        "system:memory-consolidation",
        "manual:idle:fixture-turn",
    )


@pytest.mark.asyncio
async def test_hook_command_racing_an_automatic_pass_does_not_repeat_the_hook(factory):
    await assign(factory, hook_id="system:memory-consolidation")
    await assign(factory, hook_id="system:self-improvement")
    service = runtime(factory)
    service.providers.guardrails.streams["session-hooks"] = learning_events("read")
    original = service.match

    async def automatic_pass_wins(**kwargs):
        if kwargs.get("manual_hook_id"):
            # The automatic pass commits after /hook looked for runs, before it locks.
            service.match = original
            await service._match_idle("conv-hooks")
        return await original(**kwargs)

    service.match = automatic_pass_wins
    run = await service.run_manual(conversation(), session(), OWNER, "system:memory-consolidation")
    assert run.hook_id == COMBINED_HOOK_ID
    assert [row.hook_id for row in await runs(factory)] == [COMBINED_HOOK_ID]


@pytest.mark.asyncio
async def test_an_apps_hook_joins_the_pass_and_stops_when_the_app_is_removed(factory):
    await install_journal(factory)
    await assign(factory, hook_id=JOURNAL_HOOK)
    await assign(factory, hook_id="system:memory-consolidation")
    service = runtime(factory)
    await service.scan()
    prompt = service.scheduler.submit_turn.await_args.args[1]
    assert "## Capture open loops" in prompt and "cognis-journal" in prompt
    async with factory() as db:
        setup = await db.get(PackageConfigurationRow, "pcfg_owner")
        setup.status = "removed"
        await db.commit()
        # The assignment stays; it no longer resolves and is listed for removal.
        assert await db.get(AgentHookAssignmentRow, ("agent-hooks", JOURNAL_HOOK)) is not None
        with pytest.raises(HookError, match="Hook not found"):
            await manage_hooks(db, owner=OWNER, action="hooks_get", hook_id=JOURNAL_HOOK)
    # Other hooks of the agent keep running without it (a new quiet period).
    async with factory() as db:
        await db.execute(AgentHookRunRow.__table__.delete())
        await db.commit()
    await service.scan()
    (run,) = await runs(factory)
    assert run.hook_id == "system:memory-consolidation"


async def match_idle(service, occurrence):
    """Match one quiet period directly, as the idle timer does when it is due."""
    service._idle_origin = AsyncMock(
        return_value=(occurrence, datetime.now(UTC), datetime.now(UTC))
    )
    async with service.session_factory() as db:
        source = await db.get(Session, "session-hooks")
    await service.match(
        conversation=conversation(),
        session=source,
        triggers=["conversation_idle"],
        occurrence=occurrence,
        context={"turn": {"id": occurrence.removeprefix("idle:")}, "idle": {"seconds": 9999}},
    )


@pytest.mark.asyncio
async def test_a_hook_running_alone_after_a_combined_pass_keeps_its_window(factory):
    await assign(factory, hook_id="system:memory-consolidation")
    await assign(factory, hook_id="system:self-improvement")
    service = runtime(factory)
    stream = service.providers.guardrails.streams["session-hooks"] = learning_events("read")
    await match_idle(service, "idle:turn-learning")
    async with factory() as db:
        (first,) = (await db.scalars(select(AgentHookRunRow))).all()
        assert first.hook_id == COMBINED_HOOK_ID
        first.status, first.finished_at = "completed", datetime.now(UTC)
        await db.commit()
    stream.append(
        {
            "seq": len(stream) + 1,
            "type": "user_message",
            "data": {"turn_id": "turn-thanks", "content": "Thanks"},
        }
    )
    read_events = service.providers.guardrails.read_events.side_effect
    service.providers.guardrails.read_events.side_effect = RuntimeError("history unavailable")
    await match_idle(service, "idle:turn-thanks")
    service.providers.guardrails.read_events.side_effect = read_events
    await match_idle(service, "idle:turn-thanks")
    # The work the combined pass already learned from does not make it learn again.
    async with factory() as db:
        later = (
            await db.scalars(
                select(AgentHookRunRow.hook_id).where(
                    AgentHookRunRow.occurrence == "idle:turn-thanks"
                )
            )
        ).all()
    assert later == [COMBINED_HOOK_ID]


@pytest.mark.asyncio
async def test_each_part_judges_only_the_work_since_its_own_last_run(factory):
    await assign(factory, hook_id="system:self-improvement")
    # A part whose condition never held reads all history; that must not hand the
    # learning part work it already learned from.
    await assign(
        factory,
        {
            "name": "Docs after edits",
            "trigger": "conversation_idle",
            "mode": "fork",
            "condition": "{{ work.file_count > 0 }}",
            "prompt": "Update docs for {{ work.files_changed | join(', ') }}.",
        },
    )
    service = runtime(factory)
    stream = service.providers.guardrails.streams["session-hooks"] = learning_events("read")
    await match_idle(service, "idle:turn-learning")
    async with factory() as db:
        (first,) = (await db.scalars(select(AgentHookRunRow))).all()
        assert [part["included"] for part in first.configuration["_parts"]] == [False, True]
        first.status, first.finished_at = "completed", datetime.now(UTC)
        await db.commit()
    stream.append(
        {
            "seq": len(stream) + 1,
            "type": "user_message",
            "data": {"turn_id": "turn-thanks", "content": "Thanks"},
        }
    )
    await match_idle(service, "idle:turn-thanks")
    assert [row.occurrence for row in await runs(factory)] == ["idle:turn-learning"]


@pytest.mark.asyncio
# Characters that JSON escaping (supplementary) or the hook envelope (&) make longer.
@pytest.mark.parametrize(
    "text", ["\U0001f600" * 7500, "&" * 30000], ids=["supplementary", "ampersand"]
)
async def test_parts_beyond_the_combined_prompt_budget_run_alone_later(factory, text):
    for index in range(6):
        await assign(
            factory,
            {
                "name": f"Wide {index}",
                "trigger": "conversation_idle",
                "mode": "fork",
                "prompt": text,
            },
        )
    service = runtime(factory)
    await service.scan()
    (combined,) = [row for row in await runs(factory) if row.hook_id == COMBINED_HOOK_ID]
    parts = combined.configuration["_parts"]
    assert 1 <= len(parts) < 6 and all(part["included"] for part in parts)
    # The child records the enveloped prompt twice in one event, within Intaris's limit.
    prompt = service.scheduler.submit_turn.await_args.args[1]
    assert 2 * len(json.dumps(prompt, separators=(",", ":"))) < INTARIS_EVENT_DATA_MAX_CHARS
    (snapshot,) = [
        event["data"]
        for event in service.providers.guardrails.streams["session-hooks"]
        if event["data"].get("event") == "hook_snapshot"
        and event["data"]["hook_run_id"] == combined.run_id
    ]
    assert len(json.dumps(snapshot, separators=(",", ":"))) <= INTARIS_EVENT_DATA_MAX_CHARS
    # The ones left out are uncovered and run on their own.
    await service._match_idle("conv-hooks")
    assert len(await runs(factory)) == 1 + 6 - len(parts)


@pytest.mark.asyncio
async def test_run_history_finds_a_hooks_runs_behind_many_newer_passes(factory):
    await assign(factory, hook_id="system:memory-consolidation")
    now = datetime.now(UTC)

    def run(run_id, hook_id, minutes_ago, parts=()):
        return AgentHookRunRow(
            run_id=run_id,
            hook_id=hook_id,
            hook_revision=1,
            owner_email=OWNER,
            agent_id="agent-hooks",
            conversation_id="conv-hooks",
            source_session_id="session-hooks",
            occurrence=run_id,
            configuration={
                "_parts": [{"hook_id": part, "revision": 1, "included": True} for part in parts]
            },
            status="completed",
            created_at=now - timedelta(minutes=minutes_ago),
        )

    async with factory() as db:
        db.add(run("old-memory", "system:memory-consolidation", 2000))
        db.add_all(
            run(f"other-{index}", COMBINED_HOOK_ID, index, ["system:self-improvement", "hook_x"])
            for index in range(600)
        )
        await db.commit()
    assert [item["run_id"] for item in await runs_of(factory, "system:memory-consolidation")] == [
        "old-memory"
    ]


def test_an_app_hook_is_a_valid_prompt():
    definition = {
        "name": "Digest",
        "trigger": "conversation_idle",
        "mode": "fork",
        "prompt": "Summarise.",
    }
    assert PackageHookSpec(name="digest", definition=definition).definition.prompt == "Summarise."
    with pytest.raises(ValidationError, match="must be a prompt"):
        PackageHookSpec(
            name="tool",
            definition={
                **definition,
                "mode": "fresh",
                "action": "tool_call",
                "prompt": "",
                "tool_call": {"tool": "builtin:list_conversations"},
            },
        )
    with pytest.raises(ValidationError):
        PackageHookSpec(name="broken", definition={**definition, "prompt": "{{ unclosed"})
    with pytest.raises(ValidationError):
        PackageHookSpec(name="Bad Name", definition=definition)


@pytest.mark.asyncio
@pytest.mark.parametrize("upgrade_path", ["bootstrap", "alembic"])
async def test_run_separately_column_upgrade_keeps_assignments_combined(factory, upgrade_path):
    from cognis.bootstrap import run_schema_bootstrap

    migration = importlib.import_module(
        "cognis.store.migrations.versions.256_hook_assignment_run_separately"
    )
    await assign(factory, hook_id="system:memory-consolidation")
    engine = factory.kw["bind"]

    def columns(sync):
        return {column["name"] for column in inspect(sync).get_columns("agent_hook_assignments")}

    async with engine.begin() as connection:

        def downgrade(sync):
            with Operations.context(MigrationContext.configure(sync)):
                migration.downgrade()

        await connection.run_sync(downgrade)
        assert "run_separately" not in await connection.run_sync(columns)
    for _ in range(2):
        if upgrade_path == "bootstrap":
            await run_schema_bootstrap(engine)
        else:
            async with engine.begin() as connection:

                def upgrade(sync):
                    with Operations.context(MigrationContext.configure(sync)):
                        migration.upgrade()

                await connection.run_sync(upgrade)
    async with engine.connect() as connection:
        assert "run_separately" in await connection.run_sync(columns)
    async with factory() as db:
        row = await db.get(AgentHookAssignmentRow, ("agent-hooks", "system:memory-consolidation"))
        assert row.run_separately is False
        items = (
            await manage_hooks(
                db, owner=OWNER, action="hook_assignments_get", agent_id="agent-hooks"
            )
        )["items"]
        assert items[0]["run_separately"] is False
