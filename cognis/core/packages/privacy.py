"""Lineage policy for personal package resources."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.models.artifact import MEMORY_STORE_PURPOSES
from cognis.store.models import (
    ArtifactRecordRow,
    DeliverableRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    PackageVersionRow,
)

# What ``personal_setup`` names for a notes memory store, which no setup protects.
MEMORY_STORE_SETUP = "memory_store"


async def personal_setup(
    session: AsyncSession, row: ArtifactRecordRow | DeliverableRow
) -> str | None:
    """Return the protecting configuration, including older revisions and mirrors.

    A notes memory store is personal too (``MEMORY_STORE_SETUP``): the person's
    own file, never shared, published or read by other members.
    """
    if isinstance(row, ArtifactRecordRow) and row.purpose in MEMORY_STORE_PURPOSES:
        return MEMORY_STORE_SETUP
    lineage = row.lineage_id or (
        row.deliverable_id if isinstance(row, DeliverableRow) else row.artifact_id
    )
    setup: str | None = await session.scalar(protecting_setup(lineage).limit(1))
    return setup


async def personal_setups(
    session: AsyncSession, rows: Iterable[ArtifactRecordRow | DeliverableRow]
) -> dict[str, str | None]:
    """``personal_setup`` for many rows in one statement, keyed by lineage ID."""
    rows = list(rows)
    lineages = sorted(
        {
            row.lineage_id
            or (row.deliverable_id if isinstance(row, DeliverableRow) else row.artifact_id)
            for row in rows
        }
    )
    if not lineages:
        return {}
    found = await session.execute(
        sa.union_all(
            *(
                sa.select(
                    sa.literal(lineage).label("lineage"),
                    protecting_setup(lineage).limit(1).scalar_subquery().label("setup"),
                )
                for lineage in lineages
            )
        )
    )
    personal = {lineage: setup for lineage, setup in found.all()}
    for row in rows:
        if isinstance(row, ArtifactRecordRow) and row.purpose in MEMORY_STORE_PURPOSES:
            personal[row.lineage_id or row.artifact_id] = MEMORY_STORE_SETUP
    return personal


def within_personal_scope(model: Any, email: str | None) -> Any:
    """Apply a ceiling to existing rights, including project and direct grants."""
    ref = model.artifact_id if model is ArtifactRecordRow else model.deliverable_id
    ordinary = ~protecting_setup(sa.func.coalesce(model.lineage_id, ref)).exists()
    if model is ArtifactRecordRow:
        ordinary = sa.and_(
            ordinary,
            sa.or_(model.purpose.is_(None), model.purpose.not_in(MEMORY_STORE_PURPOSES)),
        )
    return sa.or_(model.owner_email == email, ordinary) if email else ordinary


PERSONAL_LINK_ERROR = "Cannot create a public link to a personal document."


async def public_ref_allowed(session: AsyncSession, ref: str) -> bool:
    row: ArtifactRecordRow | DeliverableRow | None = (
        await session.get(DeliverableRow, ref)
        if ref.startswith("dlv_")
        else await session.get(ArtifactRecordRow, ref)
    )
    return row is not None and not await personal_setup(session, row)


def protecting_setup(lineage: Any) -> Any:
    """Look up protection by immutable lineage, not the current revision."""
    config = PackageConfigurationRow
    version = PackageVersionRow
    ledger = PackageLedgerRow
    # A deliverable mirror may carry the exact revision ID as its artifact lineage.
    revisions = DeliverableRow.__table__.alias()
    root = (
        sa.select(revisions.c.lineage_id)
        .where(revisions.c.deliverable_id == lineage)
        .correlate_except(revisions)
        .scalar_subquery()
    )
    return (
        sa.select(config.configuration_id)
        .join(ledger, ledger.configuration_id == config.configuration_id)
        .join(
            version,
            sa.and_(
                version.package_id == config.package_id, version.version == config.package_version
            ),
        )
        .where(
            ledger.resource_id == sa.func.coalesce(root, lineage),
            ledger.kind.in_(("duckdb_artifact", "rich_document")),
            version.manifest["app"]["personal_only"].as_boolean().is_(True),
            # An object a setup adopted as it is keeps the access its owner gave it,
            # whatever release the setup is pinned to (``adoption``).
            ledger.detail["in_place"].as_boolean().is_not(True),
        )
        .correlate_except(config, ledger, version)
    )
