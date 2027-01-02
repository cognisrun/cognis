"""A ledger row of a kind this release does not know, as a newer replica writes it.

During a rolling upgrade a newer controller can record resources of new kinds in a
setup's ledger while older replicas still serve reads and plans. An older replica
must read such a setup, plan and apply its updates and its removal, and leave the
row alone for the release that knows it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa

from cognis.store.models import PackageConfigurationRow, PackageLedgerRow
from tests.unit.package_env import OWNER, package_env
from tests.unit.test_journal_package import NEW_CONFIG, make_service, plan

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
FUTURE = {"kind": "future_kind", "resource_id": "future-1", "detail": {"digest": "abc"}}


async def future_row(env, configuration_id: str) -> dict | None:
    async with env.factory() as db:
        row = await db.get(PackageLedgerRow, (configuration_id, "future"))
        if row is None:
            return None
        return {"kind": row.kind, "resource_id": row.resource_id, "detail": row.detail}


@BACKENDS
async def test_an_unknown_ledger_kind_is_left_alone(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        setup = await plan(service, action="configure", config=NEW_CONFIG)
        applied = await service.apply_plan(OWNER, setup.plan_id, setup.plan_hash)
        configuration = applied.configuration_id
        assert configuration is not None
        async with env.factory() as db:
            db.add(
                PackageLedgerRow(
                    configuration_id=configuration,
                    resource_key="future",
                    applied_at=datetime.now(UTC),
                    **FUTURE,
                )
            )
            await db.commit()

        detail = await service.get_configuration(OWNER, configuration)
        (summary,) = [c for c in await service.list_configurations(OWNER) if c.id == configuration]
        assert (detail.health.status, summary.health_status) == ("ok", "ok")
        assert "future" not in {item.key for item in detail.resources}

        update = await plan(
            service, action="configure", configuration_id=configuration, config=NEW_CONFIG
        )
        assert "future" not in {op.resource_key for op in update.operations}
        assert (await service.apply_plan(OWNER, update.plan_id, update.plan_hash)).status == (
            "applied"
        )
        assert await future_row(env, configuration) == FUTURE

        removal = await plan(service, action="remove", configuration_id=configuration)
        assert "future" not in {op.resource_key for op in removal.operations}
        assert (await service.apply_plan(OWNER, removal.plan_id, removal.plan_hash)).status == (
            "applied"
        )
        assert await future_row(env, configuration) == FUTURE
        async with env.factory() as db:
            status = await db.scalar(
                sa.select(PackageConfigurationRow.status).where(
                    PackageConfigurationRow.configuration_id == configuration
                )
            )
        assert status == "removed"


@BACKENDS
async def test_a_plan_with_an_unknown_operation_kind_is_refused_before_any_write(
    tmp_path: Path, backend: str
) -> None:
    from cognis.core.packages.planner import PackageError
    from cognis.store.models import PackagePlanRow

    async with package_env(tmp_path, backend) as env:
        service = await make_service(env)
        setup = await plan(service, action="configure", config=NEW_CONFIG)
        configuration = (
            await service.apply_plan(OWNER, setup.plan_id, setup.plan_hash)
        ).configuration_id
        update = await plan(
            service, action="configure", configuration_id=configuration, config=NEW_CONFIG
        )
        # A newer replica planned an operation of a kind this release does not know.
        async with env.factory() as db:
            row = await db.get(PackagePlanRow, update.plan_id)
            future = {
                **row.operations[0],
                "index": len(row.operations),
                "kind": "future_kind",
                "resource_key": "future",
                "action": "create",
            }
            row.operations = [*row.operations, future]
            await db.commit()

        async def state() -> tuple:
            async with env.factory() as db:
                plan_row = await db.get(PackagePlanRow, update.plan_id)
                setup_row = await db.get(PackageConfigurationRow, configuration)
                ledger = await db.scalar(sa.select(sa.func.count()).select_from(PackageLedgerRow))
                return (
                    plan_row.status,
                    plan_row.claim_token,
                    plan_row.operation_results,
                    setup_row.ledger_version,
                    setup_row.claim_plan_id,
                    setup_row.updated_at,
                    ledger,
                )

        before = await state()
        with pytest.raises(PackageError) as refused:
            await service.apply_plan(OWNER, update.plan_id, update.plan_hash)
        assert (refused.value.status, refused.value.code) == (409, "plan_needs_newer_cognis")
        assert await state() == before

        # Nor does recovery take over such a plan a newer replica was applying: it could
        # not settle what the unknown operation did.
        lost = datetime(2020, 1, 1, tzinfo=UTC)
        async with env.factory() as db:
            row = await db.get(PackagePlanRow, update.plan_id)
            row.status, row.claim_token, row.claimed_at = "applying", "newer-replica", lost
            await db.commit()
        assert await service.recover(owner_email=OWNER) == 0
        async with env.factory() as db:
            row = await db.get(PackagePlanRow, update.plan_id)
            assert (row.status, row.claim_token) == ("applying", "newer-replica")
