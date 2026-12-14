"""The per-package fence every package lifecycle operation and apply claim takes.

Lock order: a schedule fire claim takes its schedule lease, then the fence, then
the schedule row; package operations take the fence first and never take leases.
"""

from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.store.models import PackageConfigurationRow, PackageFenceRow, PackageLedgerRow


async def lock_package(session: AsyncSession, package_id: str) -> None:
    """Take the package's fence row for the rest of the transaction, creating it first."""
    from cognis.store.queries import insert_row_if_absent

    await insert_row_if_absent(
        session,
        PackageFenceRow.__table__,  # type: ignore[arg-type]
        {"package_id": package_id, "created_at": datetime.now(UTC)},
        index_elements=["package_id"],
    )
    await session.execute(
        sa.select(PackageFenceRow.package_id)
        .where(PackageFenceRow.package_id == package_id)
        .with_for_update()
    )


async def admit_package_fire(session: AsyncSession, schedule_id: str) -> bool:
    """Fence a schedule fire against an apply of the configuration that owns it.

    For a schedule in a live configuration's ledger, lock its package fence and
    refuse while the configuration has an apply claim (the fire stays due and runs
    after the claim clears). The caller's fire row, committed in this transaction
    under the fence, is the reservation the apply claim counts.
    """
    owner = (
        await session.execute(
            sa.select(PackageConfigurationRow.configuration_id, PackageConfigurationRow.package_id)
            .join(
                PackageLedgerRow,
                PackageLedgerRow.configuration_id == PackageConfigurationRow.configuration_id,
            )
            .where(
                PackageLedgerRow.kind == "schedule",
                PackageLedgerRow.resource_id == schedule_id,
                PackageConfigurationRow.status != "removed",
            )
            .limit(1)
        )
    ).one_or_none()
    if owner is None:
        return True
    configuration_id, package_id = owner
    await lock_package(session, package_id)
    claim = await session.scalar(
        sa.select(PackageConfigurationRow.claim_plan_id).where(
            PackageConfigurationRow.configuration_id == configuration_id
        )
    )
    return claim is None
