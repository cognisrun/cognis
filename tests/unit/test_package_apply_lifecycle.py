"""Apply lifecycle: stale plans, concurrent applies, fenced workers and recovery."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.core.packages.applier import Applier
from cognis.core.packages.planner import PackageError
from cognis.core.schedule_management import update_user_schedule
from cognis.store.models import (
    ArtifactRecordRow,
    DeliverableRow,
    PackageClaimRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    PackagePlanRow,
    Schedule,
    WorkflowRow,
)
from tests.unit.journal_package_fixtures import build_legacy_journal
from tests.unit.package_env import BROOK, OWNER, package_env
from tests.unit.test_journal_package import NEW_CONFIG, make_service, plan, snapshot

pytestmark = pytest.mark.asyncio
CONTROLLER = "controller:test"


async def count(env: Any, model: Any, *where: Any) -> int:
    async with env.factory() as db:
        return int(await db.scalar(sa.select(sa.func.count()).select_from(model).where(*where)))


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_a_stale_plan_writes_nothing(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        legacy = await build_legacy_journal(env)
        service = await make_service(env)
        adopted = await plan(service, action="adopt", adopt={"journal": legacy.journal})

        async def later_cron(db: Any, row: Any) -> dict[str, Any]:
            return {"cron_expr": "5 8-20 * * *"}

        await update_user_schedule(
            session_factory=env.factory,
            scheduler=None,
            notification_service=None,
            owner_email=OWNER,
            schedule_id=legacy.schedules["collect"],
            prepare=later_cron,
        )
        before = await snapshot(env)

        with pytest.raises(PackageError) as stale:
            await service.apply_plan(OWNER, adopted.plan_id, adopted.plan_hash)

        assert (stale.value.status, stale.value.code) == (409, "plan_stale")
        assert await snapshot(env) == before
        for model in (PackageConfigurationRow, PackageLedgerRow, PackageClaimRow):
            assert await count(env, model) == 0
        assert (await service.get_plan(OWNER, adopted.plan_id)).status == "stale"


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_concurrent_applies_of_one_plan_let_one_win(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)

        outcomes = await asyncio.gather(
            service.apply_plan(OWNER, created.plan_id, created.plan_hash),
            service.apply_plan(OWNER, created.plan_id, created.plan_hash),
            return_exceptions=True,
        )

        applied = [item for item in outcomes if not isinstance(item, BaseException)]
        refused = [item for item in outcomes if isinstance(item, PackageError)]
        assert [item.status for item in applied] == ["applied"], outcomes
        assert [(item.status, item.code) for item in refused] == [(409, "plan_not_pending")]
        assert await count(env, PackageConfigurationRow) == 1
        assert await count(env, Schedule) == 4


async def test_two_plans_of_one_configuration_cannot_both_apply(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        configuration = result.configuration_id
        first = await plan(
            service,
            action="configure",
            configuration_id=configuration,
            config={**NEW_CONFIG, "collector": {"agent_id": "atlas", "cron": "*/10 7-21 * * *"}},
        )
        second = await plan(
            service,
            action="configure",
            configuration_id=configuration,
            config={**NEW_CONFIG, "collector": {"agent_id": "atlas", "cron": "*/20 7-21 * * *"}},
        )

        outcomes = await asyncio.gather(
            service.apply_plan(OWNER, first.plan_id, first.plan_hash),
            service.apply_plan(OWNER, second.plan_id, second.plan_hash),
            return_exceptions=True,
        )

        applied = [item for item in outcomes if not isinstance(item, BaseException)]
        refused = [item for item in outcomes if isinstance(item, PackageError)]
        assert [item.status for item in applied] == ["applied"], outcomes
        assert len(refused) == 1 and refused[0].status == 409
        assert refused[0].code in {"configuration_busy", "plan_stale"}


def interrupt_at(
    monkeypatch: pytest.MonkeyPatch, service: Any, key: str, *, after_mutation: bool
) -> None:
    """Recover the plan as a dead controller's when the apply reaches ``key``."""
    original = Applier._apply

    async def apply(self: Applier, op: dict[str, Any]) -> Any:
        if op["resource_key"] == key and not after_mutation:
            await service.recover(dead_owners={CONTROLLER})
        outcome = await original(self, op)
        if op["resource_key"] == key and after_mutation:
            await service.recover(dead_owners={CONTROLLER})
        return outcome

    monkeypatch.setattr(Applier, "_apply", apply)


async def test_a_fenced_worker_writes_no_ledger_row_and_no_further_resource(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        interrupt_at(monkeypatch, service, "workflow.handler", after_mutation=False)

        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)

        assert result.status == "interrupted"
        ledger = await count(
            env, PackageLedgerRow, PackageLedgerRow.configuration_id == result.configuration_id
        )
        # The journal and its three grants; the workflow's own create was fenced.
        assert ledger == 4
        assert await count(env, WorkflowRow, WorkflowRow.is_system.is_(False)) == 0
        assert await count(env, Schedule) == 0
        detail = await service.get_configuration(OWNER, result.configuration_id or "")
        assert detail.status == "needs_attention"


@pytest.mark.parametrize(
    "key", ["journal", "workflow.collect", "dashboard", "settings", "schedule.collect"]
)
async def test_an_interrupted_plan_is_never_resumed_and_a_new_plan_finds_its_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        interrupt_at(monkeypatch, service, key, after_mutation=True)

        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)

        assert result.status == "interrupted"
        monkeypatch.undo()
        configuration = result.configuration_id
        assert configuration is not None
        async with env.factory() as db:
            ledger = set(
                await db.scalars(
                    sa.select(PackageLedgerRow.resource_key).where(
                        PackageLedgerRow.configuration_id == configuration
                    )
                )
            )
        # Recovery recorded what the interrupted operation provably made; settings rows
        # have no identity of their own and are found from live state.
        assert (key in ledger) == (key != "settings")
        with pytest.raises(PackageError) as again:
            await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        assert again.value.code == "plan_not_pending"

        recovered = await plan(service, action="configure", configuration_id=configuration)

        found = next(op for op in recovered.operations if op.resource_key == key)
        assert found.action in {"adopt", "noop"}, found
        done = await service.apply_plan(OWNER, recovered.plan_id, recovered.plan_hash)
        assert done.status == "applied", done
        assert await count(env, Schedule) == 4
        assert await count(env, WorkflowRow, WorkflowRow.is_system.is_(False)) == 3
        assert (
            await count(
                env,
                ArtifactRecordRow,
                ArtifactRecordRow.mime_type == "application/x-duckdb",
                ArtifactRecordRow.revision == 1,
            )
            == 1
        )
        assert await count(env, DeliverableRow, DeliverableRow.revision == 1) == 1
        settled = await plan(service, action="configure", configuration_id=configuration)
        assert {op.action for op in settled.operations} == {"noop"}
        assert (await service.get_configuration(OWNER, configuration)).status == "active"


async def test_an_expired_apply_lease_interrupts_the_plan(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        legacy = await build_legacy_journal(env)
        service = await make_service(env)
        adopted = await plan(service, action="adopt", adopt={"journal": legacy.journal})
        async with env.factory() as db:
            await db.execute(
                sa.update(PackagePlanRow)
                .where(PackagePlanRow.plan_id == adopted.plan_id)
                .values(
                    status="applying",
                    claim_token="lost",
                    claim_owner="controller:other",
                    claimed_at=datetime.now(UTC) - timedelta(minutes=11),
                )
            )
            await db.commit()

        assert (await service.get_plan(OWNER, adopted.plan_id)).status == "interrupted"
        # Nothing claimed the journal, so it can still be adopted.
        again = await plan(service, action="adopt", adopt={"journal": legacy.journal})
        assert again.operations[0].action == "adopt"
        assert {op.resource_id for op in again.operations if op.detail == "repair_provenance"} == {
            legacy.schedules[f"handler[{BROOK}]"]
        }


async def own_schedule(env: Any, workflow_id: str, agent: str, vars_: dict[str, Any]) -> str:
    """A schedule the owner creates outside the package."""
    from cognis.core.schedule_management import create_user_schedule
    from cognis.core.workflow_registry import WorkflowRegistry

    row = await create_user_schedule(
        session_factory=env.factory,
        scheduler=None,
        workflow_registry=WorkflowRegistry(env.factory),
        owner_email=OWNER,
        payload={
            "name": f"Own schedule of {agent}",
            "schedule_type": "cron",
            "cron_expr": "0 12 * * *",
            "timezone": "Europe/Prague",
            "agent_id": agent,
            "workflow_id": workflow_id,
            "task_template": {"title": "Own", "description": "Own.", "vars": vars_},
            "enabled": True,
            "precheck": False,
            "trigger_lineages": [],
        },
        creation_origin="owner_configured",
        configured_by_agent_id=None,
    )
    return str(row.schedule_id)


async def configured(env: Any, service: Any) -> tuple[str, dict[str, str]]:
    """A new journal set up by the package: its configuration and ledger."""
    from tests.unit.test_journal_package import ledger_of

    created = await plan(service, action="configure", config=NEW_CONFIG)
    result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
    assert result.status == "applied" and result.configuration_id
    return result.configuration_id, await ledger_of(env, result.configuration_id)


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_recovery_waits_for_a_worker_inside_a_write_and_then_fences_it(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        original = Applier.fence
        calls = 0
        recovery: list[asyncio.Task[int]] = []

        async def fence(self: Applier, db: Any) -> None:
            nonlocal calls
            await original(self, db)
            calls += 1
            if calls == 2:
                # Inside the journal's publication, after its claim check: recovery
                # of a dead controller's plan must wait for this transaction.
                recovery.append(asyncio.create_task(service.recover(dead_owners={CONTROLLER})))
                await asyncio.sleep(0.5)
                assert not recovery[0].done()

        monkeypatch.setattr(Applier, "fence", fence)

        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)

        assert await recovery[0] == 1
        # The fenced worker can return while recovery is still settling the plan.
        assert result.status in {"applying", "interrupted"}
        assert (await service.get_plan(OWNER, created.plan_id)).status == "interrupted"
        # The write under way committed and recovery recorded it; nothing after it did.
        duckdb = ArtifactRecordRow.mime_type == "application/x-duckdb"
        assert await count(env, ArtifactRecordRow, duckdb) == 1
        async with env.factory() as db:
            recorded = set(await db.scalars(sa.select(PackageLedgerRow.resource_key)))
        assert recorded == {"journal"}
        assert await count(env, WorkflowRow, WorkflowRow.is_system.is_(False)) == 0


async def test_remove_stops_when_something_starts_using_its_workflow_or_grant(
    tmp_path: Path,
) -> None:
    from cognis.core.workflow_management import create_user_workflow
    from tests.unit.package_env import CEDAR, DUNE

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        configuration, ledger = await configured(env, service)
        removal = await plan(service, action="remove", configuration_id=configuration)
        deletes = {op.resource_key: op.index for op in removal.operations if op.action == "delete"}
        assert {"workflow.handler", f"grant[{CEDAR}]"} <= set(deletes)
        # After the review, the owner starts using the handler workflow and CEDAR's access.
        await own_schedule(env, ledger["workflow.handler"], DUNE, {"journal": ledger["journal"]})
        await create_user_workflow(
            session_factory=env.factory,
            owner_email=OWNER,
            payload={
                "workflow_id": "wf_own",
                "name": "Own",
                "steps": [
                    {
                        "name": "look",
                        "type": "tool_call",
                        "tool_call": {"tool": "bash", "args": {"command": "true"}},
                    }
                ],
            },
        )
        await own_schedule(env, "wf_own", CEDAR, {"journal": ledger["journal"]})
        before = await snapshot(env)

        with pytest.raises(PackageError) as stale:
            await service.apply_plan(OWNER, removal.plan_id, removal.plan_hash)

        assert (stale.value.status, stale.value.code) == (409, "plan_stale")
        assert stale.value.details is not None
        assert {deletes["workflow.handler"], deletes[f"grant[{CEDAR}]"]} <= set(
            stale.value.details["operations"]
        )
        assert await snapshot(env) == before


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_a_matching_schedule_created_after_review_stops_the_create(
    tmp_path: Path, backend: str
) -> None:
    from tests.unit.package_env import DUNE

    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        configuration, ledger = await configured(env, service)
        handlers = [*NEW_CONFIG["handlers"], {"agent_id": DUNE}]  # type: ignore[misc]
        added = await plan(
            service,
            action="configure",
            configuration_id=configuration,
            config={**NEW_CONFIG, "handlers": handlers},
        )
        create = next(
            op for op in added.operations if op.resource_key == f"schedule.handler[{DUNE}]"
        )
        assert create.action == "create"
        await own_schedule(env, ledger["workflow.handler"], DUNE, {"journal": ledger["journal"]})

        with pytest.raises(PackageError) as stale:
            await service.apply_plan(OWNER, added.plan_id, added.plan_hash)

        assert stale.value.code == "plan_stale" and stale.value.details is not None
        assert create.index in stale.value.details["operations"]
        assert await count(env, Schedule, Schedule.agent_id == DUNE) == 1


async def test_an_unreadable_resource_makes_the_plan_stale_and_an_error_releases_the_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.packages.live import LiveReader, LiveReadError

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        configuration, _ledger = await configured(env, service)
        cron = {**NEW_CONFIG, "collector": {"agent_id": "atlas", "cron": "*/10 7-21 * * *"}}

        async def gone(*args: Any, **kwargs: Any) -> Any:
            raise LiveReadError("Source does not exist.")

        async def broken(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("storage unavailable")

        first = await plan(service, action="configure", configuration_id=configuration, config=cron)
        monkeypatch.setattr(LiveReader, "table", gone)
        with pytest.raises(PackageError) as stale:
            await service.apply_plan(OWNER, first.plan_id, first.plan_hash)
        monkeypatch.undo()
        assert stale.value.code == "plan_stale"
        assert (await service.get_plan(OWNER, first.plan_id)).status == "stale"

        second = await plan(
            service, action="configure", configuration_id=configuration, config=cron
        )
        monkeypatch.setattr(LiveReader, "table", broken)
        with pytest.raises(RuntimeError):
            await service.apply_plan(OWNER, second.plan_id, second.plan_hash)
        monkeypatch.undo()

        # Neither attempt left the configuration claimed or changed.
        assert (await service.get_plan(OWNER, second.plan_id)).status == "failed"
        async with env.factory() as db:
            row = await db.get(PackageConfigurationRow, configuration)
            assert row is not None and row.claim_plan_id is None and row.status == "active"
        third = await plan(service, action="configure", configuration_id=configuration, config=cron)
        assert (await service.apply_plan(OWNER, third.plan_id, third.plan_hash)).status == "applied"


async def test_taking_back_an_upgraded_grant_restores_the_earlier_share(tmp_path: Path) -> None:
    from cognis.core.artifact_sharing import manage_document_shares
    from cognis.core.packages.live import LiveReader
    from tests.unit.package_env import ATLAS

    async with package_env(tmp_path) as env:
        legacy = await build_legacy_journal(env)
        async with env.factory() as db:
            await manage_document_shares(
                db,
                owner_email=OWNER,
                owner_agent_id=ATLAS,
                content_ref=legacy.journal,
                action="grant",
                agent_id=BROOK,
                permission="read",
            )
            await db.commit()
        service = await make_service(env)
        adopted = await plan(service, action="adopt", adopt={"journal": legacy.journal})
        grant = next(op for op in adopted.operations if op.resource_key == f"grant[{BROOK}]")
        assert (grant.action, grant.detail) == ("update", "upgraded")
        result = await service.apply_plan(OWNER, adopted.plan_id, adopted.plan_hash)
        assert result.status == "applied" and result.configuration_id
        reader = LiveReader(env.factory, env.store, OWNER)
        assert (await reader.access(legacy.journal, BROOK)).explicit == "write"

        without = {**adopted.config, "handlers": adopted.config["handlers"][:1]}
        dropped = await plan(
            service, action="configure", configuration_id=result.configuration_id, config=without
        )
        taken = next(op for op in dropped.operations if op.resource_key == f"grant[{BROOK}]")
        assert taken.action == "delete" and taken.payload["restore"] == "read"
        applied = await service.apply_plan(OWNER, dropped.plan_id, dropped.plan_hash)

        assert applied.status == "applied", applied
        assert (await reader.access(legacy.journal, BROOK)).explicit == "read"


async def test_remove_after_an_interrupted_apply_deletes_what_it_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        interrupt_at(monkeypatch, service, "schedule.collect", after_mutation=True)
        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        monkeypatch.undo()
        assert result.status == "interrupted" and result.configuration_id
        assert await count(env, Schedule) == 1

        removal = await plan(service, action="remove", configuration_id=result.configuration_id)

        collect = next(op for op in removal.operations if op.resource_key == "schedule.collect")
        assert collect.action == "delete"
        done = await service.apply_plan(OWNER, removal.plan_id, removal.plan_hash)
        assert done.status == "applied", done
        assert await count(env, Schedule) == 0
        assert await count(env, WorkflowRow, WorkflowRow.is_system.is_(False)) == 0
        detail = await service.get_configuration(OWNER, result.configuration_id)
        assert detail.status == "removed"


UPSTREAM_SECRET = "note:Alice-private-7f3"


async def test_apply_reports_rich_binding_without_private_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core import deliverable_writes
    from cognis.models.deliverable import RichPayloadValidationError

    async def reject(**kwargs: Any) -> None:
        raise RichPayloadValidationError(
            reason="rich_binding_failed",
            path="$.pages[2].blocks[4]",
            expected=f"binding that evaluates to the concrete field contract ({UPSTREAM_SECRET})",
        )

    monkeypatch.setattr(deliverable_writes, "publish_human_rich_document", reject)
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        assert result.status == "failed" and result.configuration_id
        [failed] = [item for item in result.operation_results if item.status == "failed"]
        assert failed.error_code == "rich_binding_failed"
        assert (
            failed.error
            == "The app's document could not evaluate a data binding at $.pages[2].blocks[4]."
        )
        detail = await service.get_configuration(OWNER, result.configuration_id)
        assert detail.status_detail == failed.error
        assert UPSTREAM_SECRET not in result.model_dump_json() + detail.model_dump_json()


@pytest.mark.parametrize(
    ("upstream", "expected"),
    [
        (
            "guard",
            ("data_rejected", "The change did not pass the app’s data checks."),
        ),
        (
            "named guard",
            (
                "data_rejected",
                "The change did not pass the app’s data checks: "
                "38 rows break the rule item_without_link.",
            ),
        ),
        ("engine", ("sql_commit_failed", "The app could not save the data.")),
        (
            "unexpected",
            ("unexpected_error", "Something went wrong while saving the changes."),
        ),
    ],
)
async def test_upstream_failure_text_never_reaches_the_person(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, upstream: str, expected: tuple[str, str]
) -> None:
    from cognis.core.data_sql import sql_error
    from cognis.core.packages import applier as applier_module

    real = applier_module.controller_sql

    async def failing_write(arguments: dict[str, Any], **kwargs: Any) -> Any:
        if not str(kwargs.get("call_id", "")).endswith(":maintain:0"):
            return await real(arguments, **kwargs)
        if upstream == "guard":
            # A statement's error() quotes the row it judged.
            return sql_error("sql_user_error", message=f"item {UPSTREAM_SECRET}: unknown state")
        if upstream == "named guard":
            return sql_error(
                "sql_user_error",
                message=f"item {UPSTREAM_SECRET}: no link",
                fields={"rule": "item_without_link", "rows": 38},
            )
        if upstream == "engine":
            return sql_error(
                "sql_invalid_statement",
                message=f"Conversion Error: {UPSTREAM_SECRET}",
                fields={"error_class": "ConversionException"},
            )
        raise RuntimeError(f"storage refused {UPSTREAM_SECRET}")

    monkeypatch.setattr(applier_module, "controller_sql", failing_write)
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)

        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)

        assert result.status == "failed" and result.configuration_id
        failed = [item for item in result.operation_results if item.status == "failed"]
        assert [(item.error_code, item.error) for item in failed] == [expected]
        reloaded = await service.get_plan(OWNER, created.plan_id)
        assert [item.error for item in reloaded.operation_results if item.error] == [expected[1]]
        detail = await service.get_configuration(OWNER, result.configuration_id)
        assert detail.status_detail == expected[1]
        for shown in (result, reloaded, detail):
            assert UPSTREAM_SECRET not in shown.model_dump_json()


async def test_upstream_read_failure_text_never_reaches_the_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.data_sql import sql_error
    from cognis.core.packages import live as live_module

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        configuration, _ledger = await configured(env, service)

        async def failing_read(arguments: dict[str, Any], **kwargs: Any) -> Any:
            return sql_error("sql_user_error", message=f"item {UPSTREAM_SECRET}: unknown state")

        monkeypatch.setattr(live_module, "controller_sql", failing_read)
        with pytest.raises(PackageError) as refused:
            await plan(service, action="configure", configuration_id=configuration)

        assert (refused.value.status, refused.value.code) == (409, "resource_unavailable")
        assert (
            refused.value.message == "Journal: The app cannot open its data right now. Try again."
        )


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_deleting_a_user_removes_their_package_setups(tmp_path: Path, backend: str) -> None:
    from cognis.core.user_deletion import delete_user_data
    from cognis.store.queries import disable_user
    from tests.unit.package_env import OTHER

    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        _configuration, _ledger = await configured(env, service)
        # A plan still waiting for review, besides the applied one.
        await plan(service, action="configure", config=NEW_CONFIG)
        package_tables = (
            PackageConfigurationRow,
            PackagePlanRow,
            PackageLedgerRow,
            PackageClaimRow,
        )
        assert all([await count(env, model) for model in package_tables])
        async with env.factory() as db:
            await disable_user(db, OWNER, disabled_by=OTHER)
            await db.commit()

        async with env.factory() as db:
            deleted = await delete_user_data(db, OWNER, actor_email=OTHER, artifact_store=env.store)
            await db.commit()

        assert [await count(env, model) for model in package_tables] == [0, 0, 0, 0]
        assert {name for name in deleted if name.startswith("package_")} == {
            "package_configurations",
            "package_plans",
            "package_ledger",
            "package_claims",
        }


def own_workflow(workflow_id: str) -> dict[str, Any]:
    return {
        "workflow_id": workflow_id,
        "name": "Own",
        "steps": [
            {
                "name": "look",
                "type": "tool_call",
                "tool_call": {"tool": "bash", "args": {"command": "true"}},
            }
        ],
    }


async def test_a_workflow_the_owner_made_with_the_same_id_is_never_the_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    from cognis.core.workflow_management import create_user_workflow

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        handler_id = f"journal-handler-{hashlib.sha256(OWNER.encode()).hexdigest()[:12]}"
        original = Applier._apply

        async def owner_creates_it_first(self: Applier, op: dict[str, Any]) -> Any:
            if op["resource_key"] == "workflow.handler":
                await create_user_workflow(
                    session_factory=env.factory,
                    owner_email=OWNER,
                    payload=own_workflow(handler_id),
                )
            return await original(self, op)

        monkeypatch.setattr(Applier, "_apply", owner_creates_it_first)
        failed = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        monkeypatch.undo()
        assert failed.status == "failed" and failed.configuration_id

        removal = await plan(service, action="remove", configuration_id=failed.configuration_id)

        assert "workflow.handler" not in {op.resource_key for op in removal.operations}
        done = await service.apply_plan(OWNER, removal.plan_id, removal.plan_hash)
        assert done.status == "applied", done
        async with env.factory() as db:
            kept = await db.get(WorkflowRow, handler_id)
        assert kept is not None and kept.name == "Own"


async def test_an_interrupted_grant_upgrade_is_recovered_with_the_earlier_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.artifact_sharing import manage_document_shares
    from cognis.core.packages.live import LiveReader
    from tests.unit.package_env import ATLAS

    async with package_env(tmp_path) as env:
        legacy = await build_legacy_journal(env)
        async with env.factory() as db:
            await manage_document_shares(
                db,
                owner_email=OWNER,
                owner_agent_id=ATLAS,
                content_ref=legacy.journal,
                action="grant",
                agent_id=BROOK,
                permission="read",
            )
            await db.commit()
        service = await make_service(env)
        adopted = await plan(service, action="adopt", adopt={"journal": legacy.journal})
        interrupt_at(monkeypatch, service, f"grant[{BROOK}]", after_mutation=True)
        result = await service.apply_plan(OWNER, adopted.plan_id, adopted.plan_hash)
        monkeypatch.undo()
        assert result.status == "interrupted" and result.configuration_id
        reader = LiveReader(env.factory, env.store, OWNER)
        assert (await reader.access(legacy.journal, BROOK)).explicit == "write"

        recovered = await plan(
            service, action="configure", configuration_id=result.configuration_id
        )

        grant = next(op for op in recovered.operations if op.resource_key == f"grant[{BROOK}]")
        assert (grant.action, grant.detail) == ("noop", "upgraded")
        applied = await service.apply_plan(OWNER, recovered.plan_id, recovered.plan_hash)
        assert applied.status == "applied", applied
        without = {**recovered.config, "handlers": recovered.config["handlers"][:1]}
        dropped = await plan(
            service, action="configure", configuration_id=result.configuration_id, config=without
        )
        done = await service.apply_plan(OWNER, dropped.plan_id, dropped.plan_hash)
        assert done.status == "applied", done
        assert (await reader.access(legacy.journal, BROOK)).explicit == "read"

        # The owner gives BROOK write access again: that share is the owner's, not the
        # package's, so removing the configuration leaves it.
        async with env.factory() as db:
            await manage_document_shares(
                db,
                owner_email=OWNER,
                owner_agent_id=ATLAS,
                content_ref=legacy.journal,
                action="grant",
                agent_id=BROOK,
                permission="write",
            )
            await db.commit()
        removal = await plan(service, action="remove", configuration_id=result.configuration_id)
        assert f"grant[{BROOK}]" not in {op.resource_key for op in removal.operations}
        gone = await service.apply_plan(OWNER, removal.plan_id, removal.plan_hash)
        assert gone.status == "applied", gone
        assert (await reader.access(legacy.journal, BROOK)).explicit == "write"


async def test_an_interrupted_upgrade_of_an_observed_grant_is_taken_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.artifact_sharing import manage_document_shares
    from cognis.core.packages.live import LiveReader
    from tests.unit.package_env import ATLAS

    async with package_env(tmp_path) as env:
        legacy = await build_legacy_journal(env)
        service = await make_service(env)
        adopted = await plan(service, action="adopt", adopt={"journal": legacy.journal})
        observed = next(op for op in adopted.operations if op.resource_key == f"grant[{BROOK}]")
        assert observed.detail == "observed"
        result = await service.apply_plan(OWNER, adopted.plan_id, adopted.plan_hash)
        assert result.status == "applied" and result.configuration_id
        # The owner lowers BROOK to read; the next apply raises it again and is cut off.
        async with env.factory() as db:
            await manage_document_shares(
                db,
                owner_email=OWNER,
                owner_agent_id=ATLAS,
                content_ref=legacy.journal,
                action="grant",
                agent_id=BROOK,
                permission="read",
            )
            await db.commit()
        raised = await plan(service, action="configure", configuration_id=result.configuration_id)
        upgrade = next(op for op in raised.operations if op.resource_key == f"grant[{BROOK}]")
        assert (upgrade.action, upgrade.detail) == ("update", "upgraded")
        interrupt_at(monkeypatch, service, f"grant[{BROOK}]", after_mutation=True)
        cut = await service.apply_plan(OWNER, raised.plan_id, raised.plan_hash)
        monkeypatch.undo()
        assert cut.status == "interrupted"

        without = {**adopted.config, "handlers": adopted.config["handlers"][:1]}
        dropped = await plan(
            service, action="configure", configuration_id=result.configuration_id, config=without
        )
        taken = next(op for op in dropped.operations if op.resource_key == f"grant[{BROOK}]")
        assert taken.action == "delete" and taken.payload["restore"] == "read"
        done = await service.apply_plan(OWNER, dropped.plan_id, dropped.plan_hash)
        assert done.status == "applied", done
        reader = LiveReader(env.factory, env.store, OWNER)
        assert (await reader.access(legacy.journal, BROOK)).explicit == "read"


async def test_a_workflow_created_before_its_record_failed_belongs_to_the_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.unit.test_journal_package import ledger_of

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        original = Applier._record

        async def record(
            self: Applier, index: int, result: dict[str, Any], ledger: Any = None
        ) -> None:
            key = self.operations[index]["resource_key"]
            if result["status"] == "done" and key == "workflow.handler":
                raise RuntimeError("database connection lost")
            await original(self, index, result, ledger)

        monkeypatch.setattr(Applier, "_record", record)
        failed = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        monkeypatch.undo()
        assert failed.status == "failed" and failed.configuration_id
        handler = next(op for op in created.operations if op.resource_key == "workflow.handler")
        assert failed.operation_results[handler.index].status == "failed"
        # The plan itself reports what apply did, so a reloaded Review shows it.
        reread = await service.get_plan(OWNER, created.plan_id)
        assert reread.status == "failed" and reread.configuration_id == failed.configuration_id
        assert reread.operation_results == failed.operation_results
        recorded = await ledger_of(env, failed.configuration_id)
        assert "workflow.handler" in recorded

        removal = await plan(service, action="remove", configuration_id=failed.configuration_id)
        done = await service.apply_plan(OWNER, removal.plan_id, removal.plan_hash)

        assert done.status == "applied", done
        async with env.factory() as db:
            assert await db.get(WorkflowRow, recorded["workflow.handler"]) is None


async def test_a_workflow_the_owner_replaced_before_recovery_is_not_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.workflow_management import create_user_workflow, delete_user_workflow
    from tests.unit.test_journal_package import ledger_of

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        original = Applier._apply

        async def replace_then_recover(self: Applier, op: dict[str, Any]) -> Any:
            outcome = await original(self, op)
            if op["resource_key"] == "workflow.handler":
                handler = outcome.result["resource_id"]
                await delete_user_workflow(
                    session_factory=env.factory, workflow_id=handler, owner_email=OWNER
                )
                await create_user_workflow(
                    session_factory=env.factory, owner_email=OWNER, payload=own_workflow(handler)
                )
                await service.recover(dead_owners={CONTROLLER})
            return outcome

        monkeypatch.setattr(Applier, "_apply", replace_then_recover)
        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        monkeypatch.undo()
        assert result.status == "interrupted" and result.configuration_id
        assert "workflow.handler" not in await ledger_of(env, result.configuration_id)

        removal = await plan(service, action="remove", configuration_id=result.configuration_id)
        done = await service.apply_plan(OWNER, removal.plan_id, removal.plan_hash)

        assert done.status == "applied", done
        async with env.factory() as db:
            names = list(
                await db.scalars(sa.select(WorkflowRow.name).where(WorkflowRow.name == "Own"))
            )
        assert names == ["Own"]


async def test_a_share_the_owner_granted_again_before_recovery_is_not_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.artifact_sharing import manage_document_shares
    from cognis.core.packages.live import LiveReader
    from tests.unit.test_journal_package import ledger_of

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        original = Applier._apply

        async def regrant_then_recover(self: Applier, op: dict[str, Any]) -> Any:
            outcome = await original(self, op)
            if op["resource_key"] == f"grant[{BROOK}]":
                journal = outcome.result["resource_id"].rsplit(":", 1)[0]
                for action in ("revoke", "grant"):
                    async with env.factory() as db:
                        await manage_document_shares(
                            db,
                            owner_email=OWNER,
                            owner_agent_id=None,
                            content_ref=journal,
                            action=action,
                            agent_id=BROOK,
                            permission="write",
                        )
                        await db.commit()
                await service.recover(dead_owners={CONTROLLER})
            return outcome

        monkeypatch.setattr(Applier, "_apply", regrant_then_recover)
        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        monkeypatch.undo()
        assert result.status == "interrupted" and result.configuration_id
        ledger = await ledger_of(env, result.configuration_id)
        assert f"grant[{BROOK}]" not in ledger

        removal = await plan(service, action="remove", configuration_id=result.configuration_id)
        done = await service.apply_plan(OWNER, removal.plan_id, removal.plan_hash)

        assert done.status == "applied", done
        reader = LiveReader(env.factory, env.store, OWNER)
        assert (await reader.access(ledger["journal"], BROOK)).explicit == "write"


@pytest.mark.parametrize("kind", ["workflow", "share"])
async def test_a_replacement_made_while_recovery_settles_is_not_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    from cognis.core.artifact_sharing import manage_document_shares
    from cognis.core.packages.live import LiveReader
    from cognis.core.workflow_management import create_user_workflow, delete_user_workflow
    from tests.unit.test_journal_package import ledger_of

    key = "workflow.handler" if kind == "workflow" else f"grant[{BROOK}]"
    async with package_env(tmp_path) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        original = Applier._unrecorded
        made: dict[str, str] = {}

        async def replace_after_the_look(
            self: Applier, op: dict[str, Any], item: dict[str, Any], done: dict[str, str]
        ) -> Any:
            found = await original(self, op, item, done)
            if op["resource_key"] != key or made:
                return found
            # The owner replaces it after settlement looked, before its transaction.
            made["id"] = item["committed"]["resource_id"]
            if kind == "workflow":
                await delete_user_workflow(
                    session_factory=env.factory, workflow_id=made["id"], owner_email=OWNER
                )
                await create_user_workflow(
                    session_factory=env.factory, owner_email=OWNER, payload=own_workflow(made["id"])
                )
            else:
                for action in ("revoke", "grant"):
                    async with env.factory() as db:
                        await manage_document_shares(
                            db,
                            owner_email=OWNER,
                            owner_agent_id=None,
                            content_ref=made["id"].rsplit(":", 1)[0],
                            action=action,
                            agent_id=BROOK,
                            permission="write",
                        )
                        await db.commit()
            return found

        monkeypatch.setattr(Applier, "_unrecorded", replace_after_the_look)
        interrupt_at(monkeypatch, service, key, after_mutation=True)
        result = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        monkeypatch.undo()

        assert made and result.configuration_id
        assert (await service.get_plan(OWNER, created.plan_id)).status == "interrupted"
        ledger = await ledger_of(env, result.configuration_id)
        assert key not in ledger
        removal = await plan(service, action="remove", configuration_id=result.configuration_id)
        done = await service.apply_plan(OWNER, removal.plan_id, removal.plan_hash)
        assert done.status == "applied", done
        if kind == "workflow":
            async with env.factory() as db:
                kept = await db.get(WorkflowRow, made["id"])
            assert kept is not None and kept.name == "Own"
        else:
            reader = LiveReader(env.factory, env.store, OWNER)
            assert (await reader.access(ledger["journal"], BROOK)).explicit == "write"


async def test_a_journal_is_its_setups_as_soon_as_it_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The setup that creates a journal records it in the transaction that publishes it,
    so no other setup can adopt it while the rest of the plan still applies."""
    from tests.unit.test_journal_package import ledger_of

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        created = await plan(service, action="configure", config=NEW_CONFIG)
        original = Applier._apply
        refused: list[PackageError] = []

        async def adopt_it_meanwhile(self: Applier, op: dict[str, Any]) -> Any:
            outcome = await original(self, op)
            if op["resource_key"] == "journal" and not refused:
                journal = outcome.result["resource_id"]
                with pytest.raises(PackageError) as conflict:
                    await plan(
                        service, action="adopt", adopt={"journal": journal}, config=NEW_CONFIG
                    )
                refused.append(conflict.value)
            return outcome

        monkeypatch.setattr(Applier, "_apply", adopt_it_meanwhile)
        first = await service.apply_plan(OWNER, created.plan_id, created.plan_hash)
        monkeypatch.undo()

        (conflict,) = refused
        assert (conflict.status, conflict.code) == (409, "adopt_conflict")
        assert first.status == "applied" and first.configuration_id
        journal = (await ledger_of(env, first.configuration_id))["journal"]
        async with env.factory() as db:
            holders = list(
                await db.scalars(
                    sa.select(PackageLedgerRow.configuration_id).where(
                        PackageLedgerRow.resource_key == "journal",
                        PackageLedgerRow.resource_id == journal,
                    )
                )
            )
        assert holders == [first.configuration_id]


async def test_a_workflow_planned_as_gone_that_returns_makes_the_plan_stale(
    tmp_path: Path,
) -> None:
    from cognis.core.schedule_management import delete_user_schedule
    from cognis.core.workflow_management import create_user_workflow, delete_user_workflow
    from tests.unit.package_env import as_before_apps_owned_their_resources

    async with package_env(tmp_path) as env:
        service = await make_service(env)
        configuration, ledger = await configured(env, service)
        with as_before_apps_owned_their_resources():
            await delete_user_schedule(
                session_factory=env.factory,
                scheduler=None,
                notification_service=None,
                owner_email=OWNER,
                schedule_id=ledger["schedule.review"],
            )
            await delete_user_workflow(
                session_factory=env.factory,
                workflow_id=ledger["workflow.review"],
                owner_email=OWNER,
            )
        removal = await plan(service, action="remove", configuration_id=configuration)
        review = next(op for op in removal.operations if op.resource_key == "workflow.review")
        assert (review.action, review.detail) == ("delete", "gone")
        await create_user_workflow(
            session_factory=env.factory,
            owner_email=OWNER,
            payload=own_workflow(ledger["workflow.review"]),
        )

        with pytest.raises(PackageError) as stale:
            await service.apply_plan(OWNER, removal.plan_id, removal.plan_hash)

        assert (stale.value.status, stale.value.code) == (409, "plan_stale")


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_a_schedule_the_owner_replaced_is_taken_over_not_duplicated(
    tmp_path: Path, backend: str
) -> None:
    from cognis.core.schedule_management import delete_user_schedule
    from tests.unit.package_env import ATLAS, as_before_apps_owned_their_resources
    from tests.unit.test_journal_package import ledger_of

    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        configuration, ledger = await configured(env, service)
        with as_before_apps_owned_their_resources():
            await delete_user_schedule(
                session_factory=env.factory,
                scheduler=None,
                notification_service=None,
                owner_email=OWNER,
                schedule_id=ledger["schedule.collect"],
            )
        replacement = await own_schedule(
            env, ledger["workflow.collect"], ATLAS, {"journal": ledger["journal"]}
        )

        again = await plan(service, action="configure", configuration_id=configuration)

        collect = next(op for op in again.operations if op.resource_key == "schedule.collect")
        assert collect.action == "update" and collect.resource_id == replacement
        applied = await service.apply_plan(OWNER, again.plan_id, again.plan_hash)
        assert applied.status == "applied", applied
        assert (await ledger_of(env, configuration))["schedule.collect"] == replacement
        assert await count(env, Schedule, Schedule.workflow_id == ledger["workflow.collect"]) == 1
        settled = await plan(service, action="configure", configuration_id=configuration)
        assert {op.action for op in settled.operations} == {"noop"}
