"""Agent templates against a real store: an agent and its hooks made, kept and let go.

Everything goes through the package service, so the plans are the ones a person
reviews and applies.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackagePlan, PackagePlanRequest
from cognis.core.agent_loop import AgentLoop
from cognis.core.agent_registry import AgentRegistry
from cognis.core.orchestration_targets import OrchestrationTargetError
from cognis.core.packages.agent_template import agent_template
from cognis.core.packages.planner import PackageError
from cognis.core.packages.service import PackageRuntime, PackageService, seed_bundled_packages
from cognis.core.setup import resolve_main_assistant
from cognis.providers.backends.memory.null import NullMemoryProvider
from cognis.providers.memory.backends import MemoryBackends
from cognis.store.models import (
    Agent,
    AgentHookAssignmentRow,
    PackageConfigurationRow,
    PackageLedgerRow,
)
from tests.unit.package_env import ATLAS, BROOK, OWNER, PackageEnv, package_env

pytestmark = pytest.mark.asyncio
ASSISTANT = "cognis.assistant"
CODING = "cognis.coding-agent"
EXECUTOR = "exec-1"


async def make_service(env: PackageEnv) -> PackageService:
    async with env.factory() as db:
        await seed_bundled_packages(db)
        await db.commit()
    return PackageService(
        PackageRuntime(
            env.factory,
            env.store,
            env.official_store,
            controller_owner_id="controller:test",
            # A controller with notes memory installed; the no-op provider stands in
            # for the store, since these tests never recall or remember.
            memory=MemoryBackends({"notes": NullMemoryProvider()}),
        )
    )


async def plan(service: PackageService, package_id: str, **request: Any) -> PackagePlan:
    return await service.create_plan(
        OWNER, PackagePlanRequest.model_validate({"package_id": package_id, **request})
    )


async def apply(service: PackageService, made: PackagePlan) -> Any:
    return await service.apply_plan(OWNER, made.plan_id, made.plan_hash)


async def set_up(service: PackageService, package_id: str, settings: dict[str, Any]) -> str:
    """Make a new setup; returns its configuration ID."""
    result = await apply(
        service, await plan(service, package_id, action="configure", config=settings)
    )
    assert result.status == "applied", result.operation_results
    return str(result.configuration_id)


async def reconfigure(
    service: PackageService, package_id: str, configuration_id: str, settings: dict[str, Any]
) -> PackagePlan:
    return await plan(
        service,
        package_id,
        action="configure",
        configuration_id=configuration_id,
        config=settings,
    )


def ops(made: PackagePlan) -> dict[str, tuple[str, Any]]:
    return {op.resource_key: (op.action, op.detail) for op in made.operations}


async def agent_row(env: PackageEnv, agent_id: str) -> Agent:
    async with env.factory() as db:
        row = await db.get(Agent, agent_id)
        assert row is not None
        return row


async def hooks(env: PackageEnv, agent_id: str) -> dict[str, bool]:
    async with env.factory() as db:
        rows = await db.scalars(
            sa.select(AgentHookAssignmentRow).where(AgentHookAssignmentRow.agent_id == agent_id)
        )
        return {row.hook_id: row.enabled for row in rows}


def config(**extra: Any) -> dict[str, Any]:
    return {"name": "Penny", "executor_id": EXECUTOR, "memory": True, **extra}


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_the_assistant_template_makes_an_agent_on_model_grades(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        made = await plan(service, ASSISTANT, action="configure", config=config())
        assert ops(made) == {
            "agent": ("create", None),
            "hook.memory": ("create", "created"),
            "hook.learning": ("create", "created"),
        }
        assert all(op.risk is None for op in made.operations)
        result = await apply(service, made)
        assert result.status == "applied", result.operation_results

        agent = await agent_row(env, "penny")
        assert (agent.owner_email, agent.agent_type, agent.status) == (OWNER, "primary", "active")
        assert agent.execution["executor_id"] == EXECUTOR
        assert agent.default_agent_profile_id == "default"
        assert agent.agent_profiles["critical"]["model"] == "cognis/frontier"
        assert agent.agent_profiles["critical"]["provider_id"] is None
        assert agent.agent_profiles["chat"]["reasoning_effort"] == "low"
        # Notes memory with its settings, as an agent made with notes in the API gets.
        assert agent.capabilities["memory_backend"] == "notes"
        assert agent.capabilities["memory_backend_options"] == {"mode": "proactive"}
        # The template takes the rules evaluation wherever this Cognis offers it.
        assert agent.capabilities["intaris_evaluation"] == "rules"
        assert agent.permissions["delegation"]["primary"]["directed_by"] == "own"
        assert "manage_agents" not in (agent.tools or {}).get("opt_in_builtin_tools", [])
        assert await hooks(env, "penny") == {
            "system:memory-consolidation": True,
            "system:self-improvement": True,
        }

        again = await reconfigure(service, ASSISTANT, str(result.configuration_id), config())
        assert {op.action for op in again.operations} == {"noop"}, ops(again)


async def test_an_upgrade_keeps_every_group_the_person_changed(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        setup = await set_up(service, ASSISTANT, config())
        async with env.factory() as db:
            row = await db.get(Agent, "penny")
            profiles = dict(row.agent_profiles)
            profiles["chat"] = {**profiles["chat"], "model": "local/llama"}
            row.agent_profiles = profiles
            row.system_prompt = "My own instructions."
            row.personality = {"tone": "dry"}
            await db.commit()

        changed = await reconfigure(service, ASSISTANT, setup, config(memory=False))

        agent_op = next(op for op in changed.operations if op.kind == "agent")
        assert (agent_op.action, agent_op.detail) == ("update", "changed_locally")
        assert sorted(agent_op.payload["kept"]) == ["identity", "instructions", "profile:chat"]
        assert list(agent_op.payload["writes"]) == ["capability:memory_backend"]
        # Settings name the changed parts as soon as the person changed them.
        async with env.factory() as db:
            shown = await agent_template(db, OWNER, "penny")
        assert shown is not None
        assert shown["kept_groups"] == ["identity", "instructions", "profile:chat"]
        assert shown["kept_labels"] == ["name and description", "instructions", "profile chat"]
        result = await apply(service, changed)
        assert result.status == "applied", result.operation_results
        agent = await agent_row(env, "penny")
        assert agent.system_prompt == "My own instructions."
        assert agent.personality == {"tone": "dry"}
        assert agent.agent_profiles["chat"]["model"] == "local/llama"
        assert agent.capabilities["memory_backend"] == "none"
        async with env.factory() as db:
            shown = await agent_template(db, OWNER, "penny")
        assert shown is not None
        assert (shown["configuration_id"], shown["package_id"]) == (setup, ASSISTANT)
        assert shown["kept_groups"] == ["identity", "instructions", "profile:chat"]

        # What the person kept stays kept on the next plan too.
        later = await reconfigure(service, ASSISTANT, setup, config(memory=False))
        agent_op = next(op for op in later.operations if op.kind == "agent")
        assert (agent_op.action, sorted(agent_op.payload["kept"])) == (
            "noop",
            ["identity", "instructions", "profile:chat"],
        )


async def test_a_changed_group_stays_the_persons_when_a_later_plan_matches_it(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        setup = await set_up(service, ASSISTANT, config())
        async with env.factory() as db:
            row = await db.get(Agent, "penny")
            row.capabilities = {**row.capabilities, "memory_backend": "none"}
            row.display_name = "Penny (mine)"
            await db.commit()

        # The setup now asks for the value the person chose: it still is theirs.
        same = await reconfigure(service, ASSISTANT, setup, config(memory=False))
        agent_op = next(op for op in same.operations if op.kind == "agent")
        assert sorted(agent_op.payload["kept"]) == ["capability:memory_backend", "identity"]
        assert (await apply(service, same)).status == "applied"

        back = await reconfigure(service, ASSISTANT, setup, config())
        agent_op = next(op for op in back.operations if op.kind == "agent")
        assert agent_op.action == "noop", agent_op.payload["writes"]
        assert (await apply(service, back)).status == "applied"
        agent = await agent_row(env, "penny")
        assert (agent.capabilities["memory_backend"], agent.display_name) == (
            "none",
            "Penny (mine)",
        )


async def test_a_template_agent_is_stored_like_an_agent_made_in_the_api(tmp_path: Path) -> None:
    from cognis.models.agent import AgentCapabilities

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        setup = await set_up(service, ASSISTANT, config())
        agent = await agent_row(env, "penny")
        # The API stores every capability with its value and the name as display name
        # (tests/fixtures/agent_write_rows.json, ``api_create``).
        assert set(agent.capabilities) == set(AgentCapabilities.model_fields)
        assert agent.capabilities["analytics_enabled"] is False
        assert agent.display_name == agent.name
        assert (
            await apply(service, await reconfigure(service, ASSISTANT, setup, config(memory=False)))
        ).status == "applied"
        agent = await agent_row(env, "penny")
        assert set(agent.capabilities) == set(AgentCapabilities.model_fields)
        # Switched back to memory, it gets notes with its settings again.
        assert (
            await apply(service, await reconfigure(service, ASSISTANT, setup, config()))
        ).status == "applied"
        agent = await agent_row(env, "penny")
        assert (
            agent.capabilities["memory_backend"],
            agent.capabilities["memory_backend_options"],
        ) == ("notes", {"mode": "proactive"})


def _assistant_with(monkeypatch: pytest.MonkeyPatch, **changes: Any) -> None:
    """Serve the bundled Assistant with its agent resource changed."""
    import dataclasses

    from cognis.core.packages import service as service_module
    from cognis.core.packages.manifest import bundled_packages

    packages = dict(bundled_packages())
    package = packages[ASSISTANT]
    resources = [
        resource.model_copy(update=changes) if resource.kind == "agent" else resource
        for resource in package.manifest.resources
    ]
    manifest = package.manifest.model_copy(update={"resources": resources})
    packages[ASSISTANT] = dataclasses.replace(package, manifest=manifest)
    monkeypatch.setattr(service_module, "bundled_packages", lambda: packages)


@pytest.mark.parametrize(
    "changes",
    [
        {"capabilities": {"maximum_outcome": "allow"}},
        {"capabilities": {"minimum_outcome": "allow"}},
        {"capabilities": {"guardrails_backend": "none"}},
        {"capabilities": {"approval_mode": "unattended"}},
        {"capabilities": {"intaris_evaluation": "off"}},
        {"capabilities": {"memory_backend_options": {"scope": "all"}}},
        # Not until this Cognis has guardrail presets.
        {"capabilities": {"guardrails_preset": "balanced"}},
        {"skills": [{"skill_id": "pkg.local.alice.notes.notes"}]},
        {"skills": [{"skill_id": "no-such-skill"}]},
        # Comes with Cognis, but with its own program tools (another app's skill).
        {"skills": [{"skill_id": "cognis-journal"}]},
    ],
    ids=lambda changes: json.dumps(changes, sort_keys=True),
)
async def test_a_template_may_only_set_what_the_allowlist_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any]
) -> None:
    from cognis.core.packages.manifest import AgentSkillSpec

    if "skills" in changes:
        changes = {"skills": [AgentSkillSpec(**skill) for skill in changes["skills"]]}
    _assistant_with(monkeypatch, **changes)
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        with pytest.raises(PackageError) as refused:
            await plan(service, ASSISTANT, action="configure", config=config())
        assert refused.value.code == "template_not_allowed"


async def test_a_group_the_person_changed_stays_theirs_across_a_release_that_omits_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    group = "capability:intaris_evaluation"

    def release(**capabilities: Any) -> None:
        _assistant_with(monkeypatch, capabilities={"memory_backend": "none", **capabilities})

    async def evaluation() -> str:
        return (await agent_row(env, "penny")).capabilities["intaris_evaluation"]

    async def agent_op(made: PackagePlan) -> Any:
        return next(op for op in made.operations if op.kind == "agent")

    release(intaris_evaluation="balanced")
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        setup = await set_up(service, ASSISTANT, config(memory=False))
        async with env.factory() as db:
            row = await db.get(Agent, "penny")
            row.capabilities = {**row.capabilities, "intaris_evaluation": "strict"}
            await db.commit()

        # A release that no longer sets it, then one that asks for the person's value,
        # then one that asks for another: it stays the person's throughout.
        release()
        assert (
            await apply(service, await reconfigure(service, ASSISTANT, setup, config(memory=False)))
        ).status == "applied"
        release(intaris_evaluation="strict")
        same = await reconfigure(service, ASSISTANT, setup, config(memory=False))
        assert group in (await agent_op(same)).payload["kept"]
        assert (await apply(service, same)).status == "applied"
        release(intaris_evaluation="balanced")
        other = await reconfigure(service, ASSISTANT, setup, config(memory=False))
        assert group not in (await agent_op(other)).payload["writes"]
        assert (await apply(service, other)).status == "applied"
        assert await evaluation() == "strict"


async def test_a_capability_a_later_release_adds_is_written_unless_the_person_changed_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def release(**capabilities: Any) -> None:
        _assistant_with(monkeypatch, capabilities={"memory_backend": "none", **capabilities})

    async def kept_groups() -> list[str]:
        async with env.factory() as db:
            ledger = await db.scalar(
                sa.select(PackageLedgerRow).where(PackageLedgerRow.kind == "agent")
            )
        return list((ledger.detail or {}).get("kept_groups") or [])

    release()
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        setup = await set_up(service, ASSISTANT, config(memory=False))
        # The person changes a setting no release has set yet.
        async with env.factory() as db:
            row = await db.get(Agent, "penny")
            row.capabilities = {**row.capabilities, "analytics_enabled": True}
            await db.commit()

        release(intaris_evaluation="strict", analytics_enabled=False)
        later = await reconfigure(service, ASSISTANT, setup, config(memory=False))
        agent_op = next(op for op in later.operations if op.kind == "agent")
        assert agent_op.payload["kept"] == ["capability:analytics_enabled"]
        assert "capability:intaris_evaluation" in agent_op.payload["writes"]
        assert (await apply(service, later)).status == "applied"
        capabilities = (await agent_row(env, "penny")).capabilities
        assert (capabilities["intaris_evaluation"], capabilities["analytics_enabled"]) == (
            "strict",
            True,
        )
        assert await kept_groups() == ["capability:analytics_enabled"]


async def test_a_template_may_set_every_allowlisted_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assistant_with(
        monkeypatch,
        capabilities={
            "memory_backend": "none",
            "guardrails_backend": "intaris",
            "approval_mode": "ask",
            "analytics_enabled": True,
            "intaris_evaluation": "bounded_autonomy",
        },
    )
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        made = await plan(service, ASSISTANT, action="configure", config=config(memory=False))
        assert ops(made)["agent"] == ("create", None)


async def test_applying_an_unchanged_template_leaves_other_reviewed_plans_valid(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        setup = await set_up(service, ASSISTANT, config())
        other = await reconfigure(service, ASSISTANT, setup, config(memory=False))
        unchanged = await reconfigure(service, ASSISTANT, setup, config())
        assert {op.action for op in unchanged.operations} == {"noop"}
        assert (await apply(service, unchanged)).status == "applied"
        assert (await apply(service, other)).status == "applied"


async def ledger_state(env: PackageEnv, configuration_id: str) -> tuple[int, int]:
    """The setup's ledger version and how many ledger rows it has."""
    async with env.factory() as db:
        version = await db.scalar(
            sa.select(PackageConfigurationRow.ledger_version).where(
                PackageConfigurationRow.configuration_id == configuration_id
            )
        )
        rows = await db.scalar(
            sa.select(sa.func.count())
            .select_from(PackageLedgerRow)
            .where(PackageLedgerRow.configuration_id == configuration_id)
        )
    return int(version or 0), int(rows or 0)


async def test_every_hook_ledger_change_moves_the_ledger_version(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        setup = await set_up(service, ASSISTANT, config(memory=False))
        # One ledger write per resource made: the agent and its learning hook.
        assert await ledger_state(env, setup) == (2, 2)

        # A plan reviewed before a hook change is stale after it.
        other = await reconfigure(service, ASSISTANT, setup, config(memory=False, name="Pen"))
        with_memory = await reconfigure(service, ASSISTANT, setup, config())
        assert ops(with_memory)["hook.memory"][0] == "create"
        assert (await apply(service, with_memory)).status == "applied"
        # The agent's memory setting and the new hook.
        assert await ledger_state(env, setup) == (4, 3)
        with pytest.raises(PackageError) as stale:
            await apply(service, other)
        assert stale.value.code == "plan_stale"


async def test_a_lost_worker_after_a_hook_change_does_not_count_it_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.packages.applier import Applier

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        setup = await set_up(service, ASSISTANT, config(memory=False))
        with_memory = await reconfigure(service, ASSISTANT, setup, config())
        record = Applier._record

        async def lost_after_the_hook(
            self: Applier, index: int, result: dict[str, Any], *args: Any
        ) -> None:
            if (
                self.operations[index]["kind"] == "hook_assignment"
                and result["status"] != "running"
            ):
                raise RuntimeError("worker lost")
            await record(self, index, result, *args)

        monkeypatch.setattr(Applier, "_record", lost_after_the_hook)
        assert (await apply(service, with_memory)).status == "failed"
        monkeypatch.undo()
        # The hook change and its ledger row committed together; settling counts it
        # once: one more for the agent, one for the hook.
        assert await ledger_state(env, setup) == (4, 3)
        assert await hooks(env, "penny") == {
            "system:memory-consolidation": True,
            "system:self-improvement": True,
        }


async def test_no_setup_of_an_app_can_let_its_agent_manage_cognis(tmp_path: Path) -> None:
    # Whoever fills the form (the person or an agent): managing Cognis stays the
    # person's own agent setting, never an app's.
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        with pytest.raises(PackageError):
            await plan(service, ASSISTANT, action="configure", config=config(manage_cognis=True))


async def test_removing_a_template_keeps_the_agent_and_its_hooks(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        setup = await set_up(service, CODING, config(name="Forge"))
        removal = await plan(service, CODING, action="remove", configuration_id=setup)
        assert {op.action for op in removal.operations} == {"kept"}
        assert (await apply(service, removal)).status == "applied"

        agent = await agent_row(env, "forge")
        assert agent.status == "active"
        assert agent.permissions["delegation"]["primary"]["directed_by"] == "main"
        assert agent.skills["items"][0] == {
            "skill_id": "cognis-coding",
            "enabled": True,
            "auto_load_instructions": True,
        }
        assert await hooks(env, "forge") == {
            "system:memory-consolidation": True,
            "system:self-improvement": True,
        }
        async with env.factory() as db:
            assert await db.scalar(sa.select(sa.func.count()).select_from(PackageLedgerRow)) == 0
            # Detached: nothing names a template for the agent any more.
            assert await agent_template(db, OWNER, "forge") is None


async def test_a_hook_the_person_turned_off_stays_off(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        setup = await set_up(service, ASSISTANT, config())
        async with env.factory() as db:
            row = await db.get(AgentHookAssignmentRow, ("penny", "system:self-improvement"))
            row.enabled = False
            await db.commit()

        again = await reconfigure(service, ASSISTANT, setup, config())

        assert ops(again)["hook.learning"] == ("noop", "changed_locally")
        assert (await apply(service, again)).status == "applied"
        assert (await hooks(env, "penny"))["system:self-improvement"] is False
        detail = await service.get_configuration(OWNER, setup)
        assert {issue.code for issue in detail.health.issues} == {
            "hook_off",
            # The test store defines no inference routes.
            "grade_unavailable",
        }


async def test_a_hook_the_person_removed_or_turned_off_is_never_set_again(
    tmp_path: Path,
) -> None:
    from cognis.core.hooks import manage_hooks

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        setup = await set_up(service, ASSISTANT, config())
        async with env.factory() as db:
            await manage_hooks(
                db,
                owner=OWNER,
                action="hook_assignments_remove",
                agent_id="penny",
                hook_id="system:self-improvement",
            )
            await manage_hooks(
                db,
                owner=OWNER,
                action="hook_assignments_put",
                agent_id="penny",
                assignment={"hook_id": "system:memory-consolidation", "enabled": False},
            )
            await db.commit()
        turned_off = await reconfigure(service, ASSISTANT, setup, config())
        assert ops(turned_off)["hook.memory"] == ("noop", "opted_out")
        async with env.factory() as db:
            # Later the person turns consolidation on again by hand: only that lets the
            # app manage it again.
            await manage_hooks(
                db,
                owner=OWNER,
                action="hook_assignments_put",
                agent_id="penny",
                assignment={"hook_id": "system:memory-consolidation", "enabled": True},
            )
            await db.commit()

        again = await reconfigure(service, ASSISTANT, setup, config())
        assert ops(again)["hook.learning"] == ("noop", "opted_out")
        assert ops(again)["hook.memory"] == ("noop", "created")
        assert (await apply(service, again)).status == "applied"
        assert await hooks(env, "penny") == {"system:memory-consolidation": True}
        detail = await service.get_configuration(OWNER, setup)
        # The test store defines no inference routes; nothing else needs the person.
        assert {issue.code for issue in detail.health.issues} == {"grade_unavailable"}

        # Removing a setup whose hooks keep on removal: nothing of the person's changes.
        removal = await plan(service, ASSISTANT, action="remove", configuration_id=setup)
        assert (await apply(service, removal)).status == "applied"
        assert await hooks(env, "penny") == {"system:memory-consolidation": True}


async def test_a_name_another_agent_has_gets_its_own_id(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        made = await plan(service, ASSISTANT, action="configure", config=config(name=ATLAS))
        agent_op = next(op for op in made.operations if op.kind == "agent")
        assert agent_op.resource_id.startswith(f"{ATLAS}-")
        assert (await apply(service, made)).status == "applied"
        assert (await agent_row(env, ATLAS)).name == ATLAS


async def test_an_agent_changed_after_review_is_not_written(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        setup = await set_up(service, ASSISTANT, config())
        reviewed = await reconfigure(service, ASSISTANT, setup, config(memory=False))
        async with env.factory() as db:
            row = await db.get(Agent, "penny")
            row.capabilities = {**row.capabilities, "memory_backend": "none"}
            row.description = "Changed meanwhile."
            await db.commit()

        with pytest.raises(PackageError) as failure:
            await apply(service, reviewed)

        assert failure.value.status == 409
        assert (await agent_row(env, "penny")).description == "Changed meanwhile."


async def main_assistant(env: PackageEnv) -> str | None:
    async with env.factory() as db:
        agent = await resolve_main_assistant(db, OWNER)
        return agent.agent_id if agent is not None else None


async def test_a_choice_made_while_an_app_sets_the_main_assistant_wins(tmp_path: Path) -> None:
    from cognis.core.setup import set_main_assistant, set_main_assistant_if_unset

    async with package_env(tmp_path, "postgres") as env:
        async with env.factory() as person:
            await set_main_assistant(person, OWNER, ATLAS)

            async def app() -> str | None:
                async with env.factory() as db:
                    made = await set_main_assistant_if_unset(db, OWNER, BROOK)
                    await db.commit()
                    return made.agent_id if made is not None else None

            task = asyncio.create_task(app())
            await asyncio.sleep(0.5)
            await person.commit()
        assert await task is None
        assert await main_assistant(env) == ATLAS


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_the_assistant_becomes_the_main_assistant_unless_one_was_chosen(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        # Nobody chosen yet: the person's existing agent is only the fallback.
        assert await main_assistant(env) == ATLAS
        # A coding agent never becomes the main assistant.
        await set_up(service, CODING, config(name="Forge"))
        assert await main_assistant(env) == ATLAS

        made = await plan(service, ASSISTANT, action="configure", config=config(name="Penny"))
        agent_op = next(op for op in made.operations if op.kind == "agent")
        assert agent_op.summary == (
            "Create this agent. It becomes your main assistant unless you chose one."
        )
        assert (await apply(service, made)).status == "applied"
        assert await main_assistant(env) == "penny"

        # The coding agent takes managed work from the main assistant only.
        loop = object.__new__(AgentLoop)
        loop.providers = SimpleNamespace()
        loop.session_manager = SimpleNamespace(session_factory=env.factory)
        registry = AgentRegistry(env.factory)
        penny, atlas = await registry.get("penny"), await registry.get(ATLAS)
        assert penny is not None and atlas is not None
        target = await loop._resolve_managed_target_agent("forge", penny, user_email=OWNER)
        assert target.agent_id == "forge"
        with pytest.raises(OrchestrationTargetError):
            await loop._resolve_managed_target_agent("forge", atlas, user_email=OWNER)

        # A second assistant leaves the chosen one alone.
        await set_up(service, ASSISTANT, config(name="Iris"))
        assert await main_assistant(env) == "penny"

        # A chosen assistant that no longer qualifies is no choice any more.
        async with env.factory() as db:
            await db.execute(
                sa.update(Agent).where(Agent.agent_id == "penny").values(status="suspended")
            )
            await db.commit()
        await set_up(service, ASSISTANT, config(name="Vera"))
        assert await main_assistant(env) == "vera"
