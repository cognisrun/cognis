"""Reap the archive payload of package releases nothing references: withdrawn ones, and
those that were fetched from another Cognis instance.

Only payloads are deleted: the version row stays as a tombstone, and skill
versions a release created are never deleted, so turns admitted earlier keep
their pinned instructions and assets.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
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

# How long a fetched release stays for whoever is about to install it.
_UNUSED_FOR = timedelta(days=1)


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
    """Delete unreferenced withdrawn payloads; return how many were reaped."""
    async with session_factory() as db:
        candidates = list(
            (
                await db.execute(
                    sa.select(
                        PackageVersionRow.package_id,
                        PackageVersionRow.version,
                        PackageVersionRow.storage_ref,
                    ).where(
                        PackageVersionRow.source.in_(("instance", "federated")),
                        PackageVersionRow.withdrawn_at.is_not(None),
                        PackageVersionRow.storage_ref.is_not(None),
                    )
                )
            ).all()
        )
    reaped = 0
    for package_id, version, object_id in candidates:
        reaped += await reap_withdrawn_payload(
            session_factory, artifact_store, package_id, version, object_id
        )
    return reaped


async def reap_withdrawn_payload(
    session_factory: Any, artifact_store: Any, package_id: str, version: str, object_id: str
) -> bool:
    """Delete the payload ``object_id`` of a withdrawn release; whether it is gone now.

    The object is deleted first and the row loses its ``storage_ref`` afterwards,
    under the fence once more, so a failed or interrupted delete is retried by the
    next run. Nothing reads a withdrawn, unreferenced payload meanwhile: install,
    update and new plans refuse withdrawn releases under the same fence.

    A federated release can be fetched again, but only after its row has let go of the
    old object. So a caller that chose ``object_id`` earlier never deletes the new one.
    """
    async with session_factory() as db:
        await lock_package(db, package_id)
        row = await db.get(PackageVersionRow, (package_id, version))
        if (
            row is None
            or row.storage_ref != object_id
            or row.withdrawn_at is None
            or await _referenced(db, row, datetime.now(UTC))
        ):
            await db.rollback()
            return False
        digest = row.release_digest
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
        return False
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
    return True


async def reap_unused_remote_releases(session_factory: Any, artifact_store: Any) -> int:
    """Withdraw and reap releases of other instances that nobody here uses; return how many.

    A refused install, an update and a removed app each leave one behind. An instance that
    publishes one version after the other could otherwise fill the storage here.

    Here ``withdrawn_at`` only says that the archive goes away. The row pins the version to
    its archive, and ``import_remote_release`` fetches the same one again. Every import,
    also one that finds the archive, starts the time anew under the fence, so nothing goes
    away between an import and the install or update that it is for.
    """
    unused_since = datetime.now(UTC) - _UNUSED_FOR
    unused = (
        PackageVersionRow.source == "federated",
        PackageVersionRow.withdrawn_at.is_(None),
        PackageVersionRow.created_at < unused_since,
    )
    async with session_factory() as db:
        candidates = list(
            (
                await db.execute(
                    sa.select(PackageVersionRow.package_id, PackageVersionRow.version).where(
                        *unused
                    )
                )
            ).all()
        )
    for package_id, version in candidates:
        async with session_factory() as db:
            await lock_package(db, package_id)
            row = await db.scalar(
                sa.select(PackageVersionRow).where(
                    PackageVersionRow.package_id == package_id,
                    PackageVersionRow.version == version,
                    *unused,
                )
            )
            now = datetime.now(UTC)
            if row is not None and not await _referenced(db, row, now):
                row.withdrawn_at = now
            await db.commit()
    return await reap_withdrawn_release_payloads(session_factory, artifact_store)
