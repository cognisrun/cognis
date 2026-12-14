"""journal_add_check and a Journal package apply never lose each other's collect update.

Both write the collect workflow's program tools with a definition-digest
compare-and-set. journal_add_check runs its real program against the real
data_sql and workflow services; the concurrent writer runs between one side's
read and its write.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cognis.core.artifact_revisions import ContentActor
from cognis.core.data_sql import controller_sql
from cognis.core.packages.applier import Applier
from cognis.core.workflow_management import (
    WorkflowDigestConflict,
    get_workflow_for_management,
    update_user_workflow,
)
from cognis.core.workflow_registry import WorkflowRegistry
from cognis.store.queries import get_workflow
from tests.unit.journal_package_fixtures import LegacyJournal, build_legacy_journal
from tests.unit.journal_skill_platform import CATALOG, GMAIL, declared_assets
from tests.unit.journal_skill_support import ToolExecutionError, run_program, skill_text, tool_value
from tests.unit.package_env import ATLAS, OWNER, PackageEnv, package_env
from tests.unit.test_journal_package import make_service, plan

pytestmark = pytest.mark.asyncio
OTHER_TOOL = "mcp:mcp_0000000000bb:list_things"
EMPTY_TRANSFORM = (
    "SELECT 'x:' || check_id AS id, 'note' AS kind, 'x' AS title, NULL AS owner, "
    "'x' AS source_ref, 'x' AS fingerprint, NULL AS due_at, now() AS next_at, "
    "'silent' AS urgency, NULL::JSON AS data FROM raw WHERE false"
)


class RealTools:
    """The nested tools journal_add_check calls, backed by the real services.

    The workflow tools return and raise what the controller's get_workflow and
    update_workflow handlers return to a program.
    """

    def __init__(self, env: PackageEnv) -> None:
        self.env = env
        self.actor = ContentActor(OWNER, ATLAS, env.conversations[ATLAS], None)
        self.calls = 0
        self.conflicts = 0
        self.tools = {
            "builtin:data_sql": self.data_sql,
            "builtin:get_workflow": self.get_workflow,
            "builtin:update_workflow": self.update_workflow,
        }

    async def data_sql(self, **arguments: Any) -> Any:
        self.calls += 1
        result = await controller_sql(
            arguments,
            factory=self.env.factory,
            store=self.env.store,
            actor=self.actor,
            call_id=f"check:{self.calls}",
        )
        if result.is_error:
            raise ToolExecutionError({"text": result.output, "outcome_certainty": "known"})
        return tool_value(json.loads(result.output))

    async def get_workflow(self, workflow_id: str) -> Any:
        from cognis.api.serializers import workflow_to_response

        workflow = await get_workflow_for_management(
            workflow_registry=WorkflowRegistry(self.env.factory),
            workflow_id=workflow_id,
            owner_email=OWNER,
        )
        assert workflow is not None
        return tool_value(workflow_to_response(workflow).model_dump(mode="json"))

    async def update_workflow(self, workflow_id: str, **arguments: Any) -> Any:
        expected = arguments.pop("expected_digest", None)
        try:
            await update_user_workflow(
                session_factory=self.env.factory,
                workflow_id=workflow_id,
                owner_email=OWNER,
                editing_agent_id=ATLAS,
                editor_origin="owner_delegated",
                expected_digest=expected,
                payload=arguments,
            )
        except WorkflowDigestConflict as exc:
            self.conflicts += 1
            text = json.dumps({"error": str(exc), "code": "workflow_changed"})
            raise ToolExecutionError({"text": text, "outcome_certainty": "known"}) from exc
        return tool_value({"status": "updated"})

    async def disable_check(self, journal: str, check_id: str) -> dict[str, Any]:
        run = await run_program(
            "tools/journal_add_check.cognis.py",
            {
                "journal": journal,
                "check_id": check_id,
                "agent_id": ATLAS,
                "enabled": False,
                "_assets": {
                    name: skill_text(name) for name in declared_assets("journal_add_check")
                },
            },
            self.tools,
            CATALOG,
        )
        return dict(run.emitted)

    async def add_check(self, journal: str, check_id: str, tool: str) -> dict[str, Any]:
        run = await run_program(
            "tools/journal_add_check.cognis.py",
            {
                "journal": journal,
                "check_id": check_id,
                "agent_id": ATLAS,
                "tool": tool,
                "args": {"query": check_id},
                "transform_sql": EMPTY_TRANSFORM,
                "test_payload": "Nothing here.",
                "_assets": {
                    name: skill_text(name) for name in declared_assets("journal_add_check")
                },
            },
            self.tools,
            CATALOG,
        )
        return dict(run.emitted)


async def adopted(env: PackageEnv) -> tuple[LegacyJournal, Any, str]:
    legacy = await build_legacy_journal(env)
    service = await make_service(env)
    adopt = await plan(service, action="adopt", adopt={"journal": legacy.journal})
    result = await service.apply_plan(OWNER, adopt.plan_id, adopt.plan_hash)
    assert result.status == "applied" and result.configuration_id
    return legacy, service, result.configuration_id


EDITED = "\n# Edited by hand.\n"


async def edit_program(env: PackageEnv, workflow_id: str) -> None:
    """The owner edits the collect program, so the package's next plan restores it."""
    program = (await collect_definition(env, workflow_id))["steps"][0]["program"]
    await update_user_workflow(
        session_factory=env.factory,
        workflow_id=workflow_id,
        owner_email=OWNER,
        payload={
            "step_patches": [
                {
                    "name": "collect",
                    "set": {"program": {**program, "code": program["code"] + EDITED}},
                }
            ]
        },
    )


async def collect_definition(env: PackageEnv, workflow_id: str) -> dict[str, Any]:
    async with env.factory() as db:
        row = await get_workflow(db, workflow_id)
    assert row is not None
    return dict(row.definition)


async def test_a_package_apply_between_the_checks_read_and_write_is_kept(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        legacy, service, configuration = await adopted(env)
        collect_id = legacy.workflows["collect"]
        await edit_program(env, collect_id)
        restore = await plan(service, action="configure", configuration_id=configuration)
        assert {op.resource_key for op in restore.operations if op.action == "update"} == {
            "workflow.collect"
        }
        tools = RealTools(env)
        read = tools.tools["builtin:get_workflow"]
        reads = 0

        async def read_then_package_applies(workflow_id: str) -> Any:
            nonlocal reads
            reads += 1
            value = await read(workflow_id)
            if reads == 1:
                applied = await service.apply_plan(OWNER, restore.plan_id, restore.plan_hash)
                assert applied.status == "applied", applied
            return value

        tools.tools["builtin:get_workflow"] = read_then_package_applies

        result = await tools.add_check(legacy.journal, "parcels", GMAIL)

        assert result["changed"] is True and reads == 2 and tools.conflicts == 1
        program = (await collect_definition(env, collect_id))["steps"][0]["program"]
        # The package's restored program and the new check's tool are both there.
        assert program["code"] == skill_text("programs/collect.py")
        assert program["tools"] == [
            "builtin:data_sql",
            "builtin:manage_schedules",
            GMAIL,
        ]


async def test_a_check_written_between_the_packages_read_and_write_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path) as env:
        legacy, service, configuration = await adopted(env)
        collect_id = legacy.workflows["collect"]
        await edit_program(env, collect_id)
        restore = await plan(service, action="configure", configuration_id=configuration)
        tools = RealTools(env)
        derive = Applier._definition

        async def derive_then_check_is_added(
            self: Applier, op: dict[str, Any], payload: dict[str, Any]
        ) -> tuple[dict[str, Any], dict[str, str]]:
            derived = await derive(self, op, payload)
            added = await tools.add_check(legacy.journal, "things", OTHER_TOOL)
            assert added["collect_workflow"] == "updated"
            return derived

        monkeypatch.setattr(Applier, "_definition", derive_then_check_is_added)

        failed = await service.apply_plan(OWNER, restore.plan_id, restore.plan_hash)

        # The package did not overwrite the check's tools; it stopped instead.
        assert failed.status == "failed"
        program = (await collect_definition(env, collect_id))["steps"][0]["program"]
        assert OTHER_TOOL in program["tools"]
        assert program["code"].endswith(EDITED)
        detail = await service.get_configuration(OWNER, configuration)
        assert detail.status == "needs_attention"
        monkeypatch.undo()

        again = await plan(service, action="configure", configuration_id=configuration)
        applied = await service.apply_plan(OWNER, again.plan_id, again.plan_hash)

        assert applied.status == "applied", applied
        program = (await collect_definition(env, collect_id))["steps"][0]["program"]
        assert program["code"] == skill_text("programs/collect.py")
        assert program["tools"] == [
            "builtin:data_sql",
            "builtin:manage_schedules",
            OTHER_TOOL,
        ]
        assert (await service.get_configuration(OWNER, configuration)).status == "active"


async def test_a_check_disabled_between_the_packages_read_and_write_loses_its_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path) as env:
        legacy, service, configuration = await adopted(env)
        collect_id = legacy.workflows["collect"]
        # An earlier update of the program tools never landed: the check's tool is missing.
        program = (await collect_definition(env, collect_id))["steps"][0]["program"]
        await update_user_workflow(
            session_factory=env.factory,
            workflow_id=collect_id,
            owner_email=OWNER,
            payload={
                "step_patches": [
                    {
                        "name": "collect",
                        "set": {"program": {**program, "tools": ["builtin:data_sql"]}},
                    }
                ]
            },
        )
        repair = await plan(service, action="configure", configuration_id=configuration)
        collect = next(op for op in repair.operations if op.resource_key == "workflow.collect")
        assert collect.action == "update"
        tools = RealTools(env)
        derive = Applier._definition
        disabled: list[dict[str, Any]] = []

        async def derive_then_check_is_disabled(
            self: Applier, op: dict[str, Any], payload: dict[str, Any]
        ) -> tuple[dict[str, Any], dict[str, str]]:
            derived = await derive(self, op, payload)
            if not disabled:
                # The workflow already lacks the tool, so the check writes no workflow.
                disabled.append(await tools.disable_check(legacy.journal, "crew-health"))
            return derived

        monkeypatch.setattr(Applier, "_definition", derive_then_check_is_disabled)

        applied = await service.apply_plan(OWNER, repair.plan_id, repair.plan_hash)

        assert disabled[0]["collect_workflow"] == "unchanged"
        assert applied.status == "applied", applied
        program = (await collect_definition(env, collect_id))["steps"][0]["program"]
        assert program["tools"] == ["builtin:data_sql"]
