"""Reap the archive payload of withdrawn package releases nothing references.

Only payloads are deleted: the version row stays as a tombstone, and skill
versions a release created are never deleted, so turns admitted earlier keep
their pinned instructions and assets.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa

from cognis.core.packages.releases import (
    RELEASE_NAMESPACE,
    forget_cached_release,
    release_filename,
)
from cognis.store.models import (
    PackageAudienceRow,
    PackageConfigurationRow,
    PackagePlanRow,
    PackageVersionRow,
)
from cognis.store.package_fences import lock_package

logger = logging.getLogger(__name__)


async def _referenced(db: Any, row: PackageVersionRow, now: datetime) -> bool:
    audiences = await db.scalar(
        sa.select(sa.func.count()).where(
            PackageAudienceRow.package_id == row.package_id,
            PackageAudienceRow.removed_at.is_(None),
            sa.or_(
                PackageAudienceRow.version == row.version,
                PackageAudienceRow.pending_version == row.version,
            ),
        )
    )
    configurations = await db.scalar(
        sa.select(sa.func.count()).where(
            PackageConfigurationRow.package_id == row.package_id,
            PackageConfigurationRow.package_version == row.version,
            PackageConfigurationRow.status != "removed",
        )
    )
    plans = await db.scalar(
        sa.select(sa.func.count()).where(
            PackagePlanRow.package_id == row.package_id,
            PackagePlanRow.package_version == row.version,
            sa.or_(
                PackagePlanRow.status == "applying",
                (PackagePlanRow.status == "pending") & (PackagePlanRow.expires_at > now),
            ),
        )
    )
    return bool(audiences or configurations or plans)


async def reap_withdrawn_release_payloads(session_factory: Any, artifact_store: Any) -> int:
    """Delete unreferenced withdrawn payloads; return how many were reaped.

    The object is deleted first and the row loses its ``storage_ref`` afterwards,
    under the fence once more, so a failed or interrupted delete is retried by the
    next run. Nothing reads a withdrawn, unreferenced payload meanwhile: install,
    update and new plans refuse withdrawn releases under the same fence.
    """
    async with session_factory() as db:
        candidates = list(
            (
                await db.execute(
                    sa.select(PackageVersionRow.package_id, PackageVersionRow.version).where(
                        PackageVersionRow.source == "instance",
                        PackageVersionRow.withdrawn_at.is_not(None),
                        PackageVersionRow.storage_ref.is_not(None),
                    )
                )
            ).all()
        )
    reaped = 0
    for package_id, version in candidates:
        now = datetime.now(UTC)
        async with session_factory() as db:
            await lock_package(db, package_id)
            row = await db.get(PackageVersionRow, (package_id, version))
            if row is None or row.storage_ref is None or await _referenced(db, row, now):
                await db.rollback()
                continue
            object_id, digest = row.storage_ref, row.release_digest
            await db.rollback()
        if digest is not None:
            forget_cached_release(digest)
        try:
            await artifact_store.async_delete(
                RELEASE_NAMESPACE, object_id, release_filename(package_id, version)
            )
        except Exception as exc:
            logger.warning(
                "package release payload delete failed package_id=%s version=%s category=%s",
                package_id,
                version,
                type(exc).__name__,
            )
            continue
        async with session_factory() as db:
            await lock_package(db, package_id)
            await db.execute(
                sa.update(PackageVersionRow)
                .where(
                    PackageVersionRow.package_id == package_id,
                    PackageVersionRow.version == version,
                    PackageVersionRow.storage_ref == object_id,
                )
                .values(storage_ref=None)
            )
            await db.commit()
        reaped += 1
    return reaped
