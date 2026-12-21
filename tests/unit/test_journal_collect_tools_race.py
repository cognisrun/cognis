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
from tests.unit.package_env import (
    ATLAS,
    OWNER,
    PackageEnv,
    as_before_apps_owned_their_resources,
    package_env,
)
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
    """The owner edited the collect program (before apps owned their workflows), so the
    package's next plan restores it."""
    program = (await collect_definition(env, workflow_id))["steps"][0]["program"]
    with as_before_apps_owned_their_resources():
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
        with as_before_apps_owned_their_resources():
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


async def test_a_check_still_sets_the_tools_of_an_installed_journal_but_nothing_else(
    tmp_path: Path,
) -> None:
    from cognis.core.packages.ownership import OwnedByAppError

    async with package_env(tmp_path) as env:
        legacy, service, configuration = await adopted(env)
        collect_id = legacy.workflows["collect"]

        # The tools are derived from the checks: Journal's own tool keeps writing them.
        added = await RealTools(env).add_check(legacy.journal, "parcels", GMAIL)

        assert added["collect_workflow"] == "updated"
        program = (await collect_definition(env, collect_id))["steps"][0]["program"]
        assert GMAIL in program["tools"]
        # The program itself is the app's.
        with pytest.raises(OwnedByAppError):
            await edit_program_now(env, collect_id)
        # And the tools take only what the checks derive: dropping one is refused.
        with pytest.raises(OwnedByAppError):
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
        # A tools write that also renames the workflow is a change of the app too.
        with pytest.raises(OwnedByAppError):
            await update_user_workflow(
                session_factory=env.factory,
                workflow_id=collect_id,
                owner_email=OWNER,
                payload={
                    "name": "Mine",
                    "step_patches": [
                        {"name": "collect", "set": {"program": {**program, "tools": []}}}
                    ],
                },
            )


async def test_a_check_sets_the_tools_of_a_journal_the_package_made(tmp_path: Path) -> None:
    from tests.unit.test_package_apply_lifecycle import configured

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        configuration, ledger = await configured(env, service)
        collect_id = ledger["workflow.collect"]

        added = await RealTools(env).add_check(ledger["journal"], "parcels", GMAIL)

        assert added["collect_workflow"] == "updated"
        program = (await collect_definition(env, collect_id))["steps"][0]["program"]
        assert GMAIL in program["tools"]


async def test_an_echo_of_an_apps_workflow_changes_nothing(tmp_path: Path) -> None:
    from cognis.store.models import Schedule

    async with package_env(tmp_path) as env:
        legacy, service, configuration = await adopted(env)
        collect_id = legacy.workflows["collect"]
        async with env.factory() as db:
            before = (await db.get(Schedule, legacy.schedules["collect"])).creation_origin
        program = (await collect_definition(env, collect_id))["steps"][0]["program"]

        # An agent echoes the definition as it is, from an origin that may not grant.
        row = await update_user_workflow(
            session_factory=env.factory,
            workflow_id=collect_id,
            owner_email=OWNER,
            payload={"step_patches": [{"name": "collect", "set": {"program": program}}]},
            editing_agent_id=ATLAS,
            editor_origin="agent_composed",
        )

        # The caller gets the workflow as it is, readable after the call.
        assert row.workflow_id == collect_id
        assert row.definition["steps"][0]["program"] == program
        async with env.factory() as db:
            assert (await db.get(Schedule, legacy.schedules["collect"])).creation_origin == before


async def set_recorded_derivations(
    env: PackageEnv, configuration: str, value: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Replace what the collect workflow's ledger row records as derived; return the old."""
    from cognis.store.models import PackageLedgerRow

    async with env.factory() as db:
        row = await db.get(PackageLedgerRow, (configuration, "workflow.collect"))
        assert row is not None
        before = (row.detail or {}).get("derived")
        row.detail = None if value is None else {**(row.detail or {}), "derived": value}
        await db.commit()
    return before


async def test_the_apply_records_what_it_derives_and_only_that_is_synced(tmp_path: Path) -> None:
    from cognis.core.packages.ownership import OwnedByAppError

    async with package_env(tmp_path) as env:
        legacy, service, configuration = await adopted(env)
        collect_id = legacy.workflows["collect"]
        recorded = await set_recorded_derivations(env, configuration, {})
        # The apply recorded the derived tools with the workflow it wrote.
        assert list(recorded or {}) == ["/steps/0/program/tools"]

        # An upgrade that stopped deriving them (recorded as nothing) makes them the app's.
        program = (await collect_definition(env, collect_id))["steps"][0]["program"]
        with pytest.raises(OwnedByAppError):
            await update_user_workflow(
                session_factory=env.factory,
                workflow_id=collect_id,
                owner_email=OWNER,
                payload={
                    "step_patches": [
                        {
                            "name": "collect",
                            "set": {"program": {**program, "tools": [*program["tools"], GMAIL]}},
                        }
                    ]
                },
            )

        # A setup applied before the record existed (no record) goes by its newest applied
        # plan: one that stopped deriving the tools revokes what an older one derived,
        # so the very edit the older derivation allows is refused.
        await set_recorded_derivations(env, configuration, None)
        newer = await applied_again_without_derivations(env, configuration)
        with pytest.raises(OwnedByAppError):
            await RealTools(env).add_check(legacy.journal, "parcels", GMAIL)
        # Without that newer plan, the older derivation lets the check sync.
        await forget_plan(env, newer)
        added = await RealTools(env).add_check(legacy.journal, "parcels", GMAIL)
        assert added["collect_workflow"] == "updated"
        program = (await collect_definition(env, collect_id))["steps"][0]["program"]
        assert GMAIL in program["tools"]


async def test_a_noop_that_only_records_derivations_holds_the_workflow_on_postgres(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plan whose only change is how the collect tools are derived records that while it
    holds the workflow's row, which every edit and tool sync of the workflow locks first;
    a check added afterwards syncs against what the apply recorded. On PostgreSQL, where
    the row lock is real."""
    import asyncio

    import sqlalchemy as sa
    from sqlalchemy.exc import DBAPIError

    from cognis.store.models import WorkflowRow

    async def workflow_free() -> bool:
        async with env.factory() as db:
            try:
                await db.execute(
                    sa.select(WorkflowRow.workflow_id)
                    .where(WorkflowRow.workflow_id == collect_id)
                    .with_for_update(nowait=True)
                )
            except DBAPIError as exc:
                assert "could not obtain lock" in str(exc)
                return False
            finally:
                await db.rollback()
        return True

    async with package_env(tmp_path, "postgres") as env:
        legacy, service, configuration = await adopted(env)
        collect_id = legacy.workflows["collect"]
        # A setup applied before derivations were recorded: the next plan only records them.
        await set_recorded_derivations(env, configuration, None)
        record = await plan(service, action="configure", configuration_id=configuration)
        assert {op.action for op in record.operations} == {"noop"}

        locked, release = asyncio.Event(), asyncio.Event()
        derive = Applier._record_derived

        def record_after_a_pause(self: Applier, op: dict[str, Any], derived: dict[str, Any]) -> Any:
            write = derive(self, op, derived)

            async def paused(db: Any) -> None:
                # The workflow row is locked (as_reviewed ran first in this transaction).
                locked.set()
                await release.wait()
                await write(db)

            return paused

        monkeypatch.setattr(Applier, "_record_derived", record_after_a_pause)
        assert await workflow_free()
        applying = asyncio.create_task(service.apply_plan(OWNER, record.plan_id, record.plan_hash))
        try:
            await asyncio.wait_for(locked.wait(), timeout=30)
            assert not await workflow_free(), "the apply recorded derivations without the lock"
        finally:
            release.set()
        applied = await asyncio.wait_for(applying, timeout=30)
        assert await workflow_free()
        added = await RealTools(env).add_check(legacy.journal, "parcels", GMAIL)

        assert applied.status == "applied", applied
        assert added["collect_workflow"] == "updated"
        program = (await collect_definition(env, collect_id))["steps"][0]["program"]
        assert GMAIL in program["tools"]
        recorded = await set_recorded_derivations(env, configuration, None)
        assert list(recorded or {}) == ["/steps/0/program/tools"]


async def applied_again_without_derivations(env: PackageEnv, configuration: str) -> str:
    """A newer applied plan of the setup, as the newest one but deriving nothing."""
    import uuid
    from datetime import timedelta

    import sqlalchemy as sa

    from cognis.store.models import PackagePlanRow

    async with env.factory() as db:
        newest = await db.scalar(
            sa.select(PackagePlanRow)
            .where(
                PackagePlanRow.configuration_id == configuration,
                PackagePlanRow.status == "applied",
            )
            .order_by(PackagePlanRow.claimed_at.desc())
            .limit(1)
        )
        assert newest is not None and newest.claimed_at is not None
        columns = {c.key: getattr(newest, c.key) for c in PackagePlanRow.__table__.columns}
        operations = [dict(op) for op in newest.operations]
        for op in operations:
            if op["kind"] == "workflow" and op["resource_key"] == "workflow.collect":
                op["payload"] = {**op["payload"], "derived": {}}
        plan_id = f"pplan_{uuid.uuid4().hex}"
        db.add(
            PackagePlanRow(
                **{
                    **columns,
                    "plan_id": plan_id,
                    "operations": operations,
                    "claimed_at": newest.claimed_at + timedelta(seconds=1),
                }
            )
        )
        await db.commit()
    return plan_id


async def forget_plan(env: PackageEnv, plan_id: str) -> None:
    from cognis.store.models import PackagePlanRow

    async with env.factory() as db:
        await db.delete(await db.get(PackagePlanRow, plan_id))
        await db.commit()


async def edit_program_now(env: PackageEnv, workflow_id: str) -> None:
    program = (await collect_definition(env, workflow_id))["steps"][0]["program"]
    await update_user_workflow(
        session_factory=env.factory,
        workflow_id=workflow_id,
        owner_email=OWNER,
        payload={
            "step_patches": [{"name": "collect", "set": {"program": {**program, "code": "pass\n"}}}]
        },
    )
