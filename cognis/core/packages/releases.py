"""Instance package releases: publish, visibility, export, withdraw and verified loading.

A release archive is copied into package-owned storage (the artifact store under
:data:`RELEASE_NAMESPACE`, never a user artifact), so Trash or purge of the
uploaded artifact cannot affect it. Every cold read is verified against the
release digest; a small per-replica LRU keeps only verified releases.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from cognis.core.packages.federated_release import RemoteSource
from cognis.core.packages.files import MAX_PACKAGE_BYTES, ZipPackageFiles
from cognis.core.packages.manifest import LoadedPackage, load_release_files
from cognis.core.packages.planner import PackageError
from cognis.core.project_access import resolve_project_role_by_id, role_satisfies
from cognis.store.content_liveness import artifact_row_is_live
from cognis.store.document_locks import lock_content_rows
from cognis.store.models import (
    ArtifactRecordRow,
    PackageAudienceRow,
    PackageConfigurationRow,
    PackageOfferRow,
    PackagePlanRow,
    PackagePublisherRow,
    PackageVersionRow,
    User,
)
from cognis.store.package_fences import lock_package
from cognis.store.usernames import RemotePersonError, person_email

if TYPE_CHECKING:
    # validate imports the catalog, which imports the package service.
    from cognis.api.package_models import ValidationReport
    from cognis.core.packages.instance_catalogs import InstanceCatalogs, RemoteOffer
    from cognis.core.packages.store_client import OfficialStoreClient, StoreOffer

logger = logging.getLogger(__name__)

RELEASE_NAMESPACE = "packages"
# Release rows with an archive in package storage: published here, or fetched from Cognis
# Store or from another Cognis instance.
RELEASE_SOURCES = ("instance", "store", "federated")
# How many releases one other instance can add here in a day, whoever asks for them.
MAX_DAILY_IMPORTS = 50
VISIBILITIES = ("private", "projects", "people", "everyone")
_CACHE_ENTRIES = 16
_cache: OrderedDict[str, LoadedPackage] = OrderedDict()


def _now() -> datetime:
    return datetime.now(UTC)


def new_release_object_id() -> str:
    """A package-storage object ID of its own for one publish attempt.

    Not derived from the bytes: two publishes of the same archive must never share
    an object, so a failed one can delete its own without touching the other's.
    Reads verify the bytes against the release digest instead.
    """
    return f"rel_{uuid.uuid4().hex}"


def release_filename(package_id: str, version: str) -> str:
    """The archive file name of a release: ``<id>-<version>.cognispkg``."""
    return f"{package_id}-{version}.cognispkg"


def version_key(version: str) -> tuple[int, ...]:
    """SemVer ``major.minor.patch`` as a sortable key."""
    return tuple(int(part) for part in version.split("."))


async def verified_archive(artifact_store: Any, row: PackageVersionRow) -> bytes:
    """A release archive read from package storage and checked against its digest."""
    if row.release_digest is None or row.storage_ref is None:
        raise PackageError(410, "release_unavailable", "This version of the app was removed.")
    loaded = await artifact_store.async_load(
        RELEASE_NAMESPACE, row.storage_ref, release_filename(row.package_id, row.version)
    )
    data: bytes = loaded[0]
    if hashlib.sha256(data).hexdigest() != row.release_digest:
        logger.error(
            "package release failed verification",
            extra={"extra_data": {"package_id": row.package_id, "version": row.version}},
        )
        raise PackageError(500, "release_corrupt", "This version of the app could not be read.")
    return data


async def load_release(
    session_factory: Any, artifact_store: Any, package_id: str, version: str
) -> tuple[LoadedPackage, PackageVersionRow]:
    """One release published or fetched here, its bytes verified on every cold read."""
    async with session_factory() as db:
        row: PackageVersionRow | None = await db.get(PackageVersionRow, (package_id, version))
    if row is None or row.source not in RELEASE_SOURCES:
        raise PackageError(404, "package_not_found", "This app is not available.")
    source = cast(Literal["instance", "store", "federated"], row.source)
    cached = _cache.get(row.release_digest or "") if row.storage_ref is not None else None
    if cached is not None:
        _cache.move_to_end(cached.content_hash)
        return cached, row
    data = await verified_archive(artifact_store, row)
    assert row.release_digest is not None
    package = await asyncio.to_thread(
        lambda: load_release_files(ZipPackageFiles(data), str(row.release_digest), source)
    )
    _cache[row.release_digest] = package
    while len(_cache) > _CACHE_ENTRIES:
        _cache.popitem(last=False)
    return package, row


def forget_cached_release(release_digest: str) -> None:
    """Drop a release from this replica's cache (its payload was reaped)."""
    _cache.pop(release_digest, None)


# -- visibility ------------------------------------------------------------------------


async def _member(db: Any, project_id: str, email: str) -> bool:
    _, resolution = await resolve_project_role_by_id(db, project_id, email)
    return role_satisfies(resolution.role, "use")


async def release_visible_to(
    db: Any, row: PackageVersionRow, audience_type: str, audience_ref: str
) -> bool:
    """Whether a release's visibility reaches an audience (B4).

    The publisher always sees their own releases. A withdrawn release reaches
    nobody else. Bundled releases are visible to everyone.
    """
    if row.source == "bundled":
        return True
    if audience_type == "user" and audience_ref == row.published_by:
        return True
    if row.withdrawn_at is not None:
        return False
    if row.visibility == "everyone":
        return True
    targets = list(row.visibility_targets or [])
    if audience_type == "user":
        if row.visibility == "people":
            return audience_ref in targets
        if row.visibility == "projects":
            for project_id in targets:
                if await _member(db, project_id, audience_ref):
                    return True
        return False
    if audience_type == "project":
        return row.visibility == "projects" and audience_ref in targets
    return False


# -- publish ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PublishResult:
    """The validation report, and the published release unless validating only."""

    report: ValidationReport
    publisher_id: str
    published: bool


def _slug(email: str) -> str:
    local = email.split("@", 1)[0].lower()
    return re.sub(r"[^a-z0-9]+", "-", local).strip("-")[:40].strip("-") or "user"


async def publisher_id_of(db: Any, email: str) -> str:
    """The person's stored publisher ID, or the one their first publish would get."""
    existing = await db.scalar(
        sa.select(PackagePublisherRow.publisher_id).where(PackagePublisherRow.user_email == email)
    )
    if existing is not None:
        return str(existing)
    base = f"local.{_slug(email)}"
    taken = set(
        await db.scalars(
            sa.select(PackagePublisherRow.publisher_id).where(
                sa.or_(
                    PackagePublisherRow.publisher_id == base,
                    PackagePublisherRow.publisher_id.like(f"{base}-%"),
                )
            )
        )
    )
    candidate, number = base, 1
    while candidate in taken:
        number += 1
        candidate = f"{base}-{number}"
    return candidate


async def _check_targets(db: Any, actor: str, visibility: str, targets: list[str]) -> list[str]:
    if visibility not in VISIBILITIES:
        raise PackageError(422, "invalid_visibility", "Choose who can see this app.")
    if visibility in {"private", "everyone"}:
        if targets:
            raise PackageError(
                422, "invalid_visibility", "Only projects or people take a list of targets."
            )
        return []
    if not targets:
        raise PackageError(422, "invalid_visibility", "Choose at least one project or person.")
    if visibility == "people":
        try:
            targets = [await person_email(db, target) for target in targets]
        except RemotePersonError as exc:
            raise PackageError(exc.status, exc.code, str(exc)) from exc
    clean = sorted(set(targets))
    for target in clean:
        if visibility == "projects" and not await _member(db, target, actor):
            raise PackageError(
                422, "invalid_visibility", "You can only choose projects you work in."
            )
        if visibility == "people":
            user = await db.get(User, target)
            if user is None or not user.is_active:
                raise PackageError(422, "invalid_visibility", "Choose people with an account.")
    return clean


async def publish(
    session_factory: Any,
    artifact_store: Any,
    actor: str,
    archive_artifact_id: str,
    visibility: str,
    targets: list[str],
    *,
    agent_id: str | None = None,
    validate_only: bool = False,
) -> PublishResult:
    """Validate an archive the actor can read and publish it as a new release.

    The bytes are copied into package storage before the version row is inserted.
    Re-publishing a version, also a withdrawn one, is 409 ``version_exists``.
    """
    from cognis.core.artifact_access import artifact_row_unavailable, readable_artifact_ids
    from cognis.core.packages.validate import validate_archive
    from cognis.store.document_people import person_may_read_document

    async with session_factory() as db:
        record = await db.get(ArtifactRecordRow, archive_artifact_id)
        if agent_id is not None:
            readable = archive_artifact_id in await readable_artifact_ids(
                db, [archive_artifact_id], owner_email=actor, agent_id=agent_id
            )
        else:
            # A person in the UI: the human Library predicate, never the agent one.
            readable = (
                record is not None
                and not artifact_row_unavailable(record)
                and await person_may_read_document(db, record, actor)
            )
        if record is None or not readable:
            raise PackageError(404, "artifact_not_found", "This file could not be found.")
        targets = await _check_targets(db, actor, visibility, targets)
        publisher_id = await publisher_id_of(db, actor)
    if record.size_bytes > MAX_PACKAGE_BYTES:
        raise PackageError(413, "archive_too_large", "The app archive is larger than 20 MB.")
    data, _ = await artifact_store.async_load(record.namespace, record.object_id, record.filename)
    digest = hashlib.sha256(data).hexdigest()
    first = await asyncio.to_thread(validate_archive, data, publisher=publisher_id)
    existing: list[str] = []
    if first.package_id is not None:
        async with session_factory() as db:
            existing = list(
                await db.scalars(
                    sa.select(PackageVersionRow.version).where(
                        PackageVersionRow.package_id == first.package_id
                    )
                )
            )
    if first.version is not None and first.version in existing:
        raise PackageError(409, "version_exists", "This version was already published.")
    report = await asyncio.to_thread(
        lambda: validate_archive(data, existing_versions=existing, publisher=publisher_id)
    )
    if not report.ok or validate_only:
        return PublishResult(report, publisher_id, False)
    assert report.package_id is not None and report.version is not None
    if visibility != "private" and _adopts(_manifest_raw(data)):
        raise PackageError(422, "invalid_visibility", ADOPTING_STAYS_PRIVATE)
    if report.package_id.startswith("local."):
        # One source per personal app: a new version comes from its source file. An
        # archive from elsewhere is imported with package_release, which needs the
        # owner's OK; checked again under the package fence (``_insert_release``).
        async with session_factory() as db:
            head = await source_head(db, actor, await _own_releases(db, actor, report.package_id))
        if head is not None and (record.lineage_id or record.artifact_id) != (
            head.lineage_id or head.artifact_id
        ):
            raise _source_elsewhere(head.artifact_id)

    async def record_row(object_id: str) -> str:
        await _record_release(
            session_factory,
            actor,
            report,
            publisher_id,
            data,
            digest,
            object_id,
            visibility,
            targets,
            archive_artifact_id,
        )
        return object_id

    await _store_release_payload(
        session_factory, artifact_store, report.package_id, report.version, data, record_row
    )
    return PublishResult(report, publisher_id, True)


async def _store_release_payload(
    session_factory: Any,
    artifact_store: Any,
    package_id: str,
    version: str,
    data: bytes,
    record: Callable[[str], Awaitable[str | None]],
) -> None:
    """Copy release bytes into package storage, then let ``record`` commit the row.

    ``record`` gets the new object's ID and returns the storage reference the
    committed row holds. The object is this attempt's alone: when the row holds
    another (a concurrent attempt won) or the write failed or was cancelled before
    its commit, the object is deleted.
    """
    object_id = new_release_object_id()
    filename = release_filename(package_id, version)
    await artifact_store.async_save(
        RELEASE_NAMESPACE, object_id, filename, data, "application/zip", owner_email=None
    )
    try:
        used = await record(object_id)
    except BaseException:
        # Keep the object only if the row did commit (an error after the commit).
        async with session_factory() as db:
            referenced = await db.scalar(
                sa.select(PackageVersionRow.version).where(
                    PackageVersionRow.package_id == package_id,
                    PackageVersionRow.storage_ref == object_id,
                )
            )
        if referenced is None:
            await artifact_store.async_delete(RELEASE_NAMESPACE, object_id, filename)
        raise
    if used != object_id:
        await artifact_store.async_delete(RELEASE_NAMESPACE, object_id, filename)


# -- store releases --------------------------------------------------------------------


async def _check_store_package_id(db: Any, package_id: str, source: str = "store") -> None:
    """A fetched package may not take the ID of a package from any other source."""
    from cognis.core.packages.manifest import bundled_packages

    taken = package_id in await asyncio.to_thread(bundled_packages) or await db.scalar(
        sa.select(PackageVersionRow.version)
        .where(PackageVersionRow.package_id == package_id, PackageVersionRow.source != source)
        .limit(1)
    )
    if taken:
        raise PackageError(
            409, "package_id_taken", "Another app in this Cognis already uses this app's ID."
        )


def _release_date(listed: date | None) -> datetime:
    return _now() if listed is None else datetime(listed.year, listed.month, listed.day, tzinfo=UTC)


def _store_mismatch(details: dict[str, Any] | None = None) -> PackageError:
    return PackageError(
        409,
        "store_mismatch",
        "The app from Cognis Store doesn't match its listing.",
        details=details,
    )


def _check_reuse(row: PackageVersionRow, offer: StoreOffer) -> None:
    """A fetched store row serves the offer only when the index still describes it.

    Same digest, and the capabilities, ``executable`` and ``requires_cognis`` the
    validator would check on a fresh import; otherwise 409 ``store_mismatch``.
    """
    manifest = row.manifest if isinstance(row.manifest, dict) else {}
    if (
        row.source != "store"
        or row.release_digest != offer.archive.sha256
        or bool(row.executable) != offer.version.executable
        or list(row.capabilities or [])
        != [item.model_dump(mode="json") for item in offer.version.capabilities]
        or manifest.get("requires_cognis") != offer.version.requires_cognis
    ):
        raise _store_mismatch()


async def fetched_store_release(session_factory: Any, offer: StoreOffer) -> PackageVersionRow:
    """The release of an offered version that this instance already fetched (C3).

    For accepting a waiting update, which never downloads or imports: the row must
    exist and the index must still describe it (as for reuse, else 409
    ``store_mismatch``). Without it, what waits is not what can be accepted: 409
    ``pending_changed``. Writes nothing.
    """
    async with session_factory() as db:
        row: PackageVersionRow | None = await db.get(
            PackageVersionRow, (offer.package.id, offer.version.version)
        )
    if row is None:
        raise PackageError(
            409, "pending_changed", "The update waiting for your OK changed. Look again."
        )
    _check_reuse(row, offer)
    return row


async def import_store_release(
    session_factory: Any,
    artifact_store: Any,
    client: OfficialStoreClient,
    offer: StoreOffer,
) -> PackageVersionRow:
    """Fetch an offered store release into package storage, or reuse the fetched one (C3).

    Runs after authorization, consent and the offer check, and before the package
    fence of the lifecycle operation. The archive must have the exact size and digest
    of the verified index before it is unpacked, then pass the validator with the
    store rules. Under the package fence the ``store`` row is inserted, or an existing
    store row with the same digest is reused; another digest for the version is 409
    ``store_mismatch``. Nothing is written on any refusal.
    """
    from cognis.core.packages.validate import StoreExpectation, validate_archive

    package_id, version = offer.package.id, offer.version.version
    digest = offer.archive.sha256
    async with session_factory() as db:
        await _check_store_package_id(db, package_id)
        existing: PackageVersionRow | None = await db.get(PackageVersionRow, (package_id, version))
    if existing is not None:
        _check_reuse(existing, offer)
        return existing
    data = await client.download(offer)
    expected = StoreExpectation(
        package_id=package_id,
        version=version,
        publisher=offer.package.publisher,
        requires_cognis=offer.version.requires_cognis,
        executable=offer.version.executable,
        capabilities=[item.model_dump(mode="json") for item in offer.version.capabilities],
    )
    report = await asyncio.to_thread(validate_archive, data, store=expected)
    if not report.ok:
        logger.warning(
            "official store release refused package_id=%s version=%s errors=%d",
            package_id,
            version,
            len(report.errors),
        )
        own = await asyncio.to_thread(validate_archive, data)
        if not own.ok:
            # The release itself breaks a rule of this Cognis (one the store's checks
            # did not have yet), not its listing.
            raise PackageError(
                422,
                "validation_failed",
                "This version of the app can't be used with this Cognis. "
                "Ask its publisher for a newer version.",
                details={"report": own.model_dump(mode="json")},
            )
        raise _store_mismatch({"report": report.model_dump(mode="json")})
    released_at = _release_date(offer.version.released_at)
    manifest = await asyncio.to_thread(_manifest_raw, data)

    async def record(object_id: str) -> str | None:
        async with session_factory() as db:
            await lock_package(db, package_id)
            await _check_store_package_id(db, package_id)
            row = await db.get(PackageVersionRow, (package_id, version))
            if row is not None:
                _check_reuse(row, offer)
                # A concurrent import of the same release won.
                return str(row.storage_ref) if row.storage_ref is not None else None
            db.add(
                PackageVersionRow(
                    package_id=package_id,
                    version=version,
                    source="store",
                    manifest=manifest,
                    content_hash=digest,
                    created_at=_now(),
                    release_digest=digest,
                    storage_ref=object_id,
                    published_by=None,
                    visibility="everyone",
                    visibility_targets=[],
                    size_bytes=len(data),
                    released_at=released_at,
                    capabilities=[item.model_dump(mode="json") for item in report.capabilities],
                    executable=report.executable,
                )
            )
            await db.commit()
            return object_id

    await _store_release_payload(session_factory, artifact_store, package_id, version, data, record)
    async with session_factory() as db:
        row: PackageVersionRow | None = await db.get(PackageVersionRow, (package_id, version))
    assert row is not None
    return row


# -- releases of other instances --------------------------------------------------------


def _check_remote_reuse(row: PackageVersionRow, offer: RemoteOffer) -> None:
    """A fetched release serves the offer only when it was made from the offered archive."""
    if row.source != "federated" or row.remote_source is None:
        raise offer.mismatch()
    source = RemoteSource.model_validate(row.remote_source)
    if (source.origin, source.package_id, source.release_digest) != (
        offer.package.origin,
        offer.package.remote_id,
        offer.archive.sha256,
    ):
        raise offer.mismatch()


async def fetched_remote_release(session_factory: Any, offer: RemoteOffer) -> PackageVersionRow:
    """The release of an offered version that this instance already fetched.

    For accepting a waiting update, with the rules of :func:`fetched_store_release`.
    """
    async with session_factory() as db:
        row: PackageVersionRow | None = await db.get(
            PackageVersionRow, (offer.package.entry.id, offer.version.version)
        )
    if row is None:
        raise PackageError(
            409, "pending_changed", "The update waiting for your OK changed. Look again."
        )
    _check_remote_reuse(row, offer)
    return row


async def _check_import_limit(db: Any, offer: RemoteOffer) -> None:
    """Refuse more than a day's worth of releases from one instance.

    Whoever may update an app here can fetch one release after the other, and an agent can
    do it without anybody looking. Each leaves its skills behind, also when it is never
    accepted. A number bounds all of that, because an archive is limited both packed and
    unpacked, while a small one can hold much more than its size.
    """
    fetched = await db.scalar(
        sa.select(sa.func.count()).where(
            PackageVersionRow.source == "federated",
            PackageVersionRow.created_at > _now() - timedelta(days=1),
            PackageVersionRow.remote_source["origin"].as_string() == offer.package.origin,
        )
    )
    if fetched >= MAX_DAILY_IMPORTS:
        logger.warning("import limit reached instance=%s", offer.package.origin)
        raise PackageError(
            409,
            "import_limit",
            f"Too much was added from {offer.package.instance} today. Try again tomorrow.",
            details={"instance": offer.package.instance},
        )


def _release_unavailable() -> PackageError:
    return PackageError(409, "release_unavailable", "This version can't be added right now.")


async def import_remote_release(
    session_factory: Any,
    artifact_store: Any,
    client: InstanceCatalogs,
    offer: RemoteOffer,
    *,
    release_digest: str | None = None,
) -> PackageVersionRow:
    """Fetch a release that another instance offers, or reuse the fetched one (spec 08, 13.2).

    The order of :func:`import_store_release`: after authorization, consent and the offer
    check, before the package fence. The archive is checked against the listing, adapted
    to its ID here and validated; nothing is written on any refusal. The row's
    ``release_digest`` covers what is stored, and ``remote_source`` keeps the digest of what
    was sent. ``release_digest``, when given, is the release that the person was shown;
    another one is 409 ``pending_changed``.
    """
    from cognis.core.invariants.package_releases import reap_withdrawn_payload

    package_id, version = offer.package.entry.id, offer.version.version
    async with session_factory() as db:
        await _check_store_package_id(db, package_id, "federated")
        await lock_package(db, package_id)
        existing: PackageVersionRow | None = await db.get(PackageVersionRow, (package_id, version))
        if existing is not None:
            _check_remote_reuse(existing, offer)
            if existing.withdrawn_at is None:
                # Unused releases go away after a while (``reap_unused_remote_releases``).
                existing.created_at = _now()
                await db.commit()
                return existing
        leaving = existing.storage_ref if existing is not None else None
        await _check_import_limit(db, offer)
        await db.rollback()
    # An archive on the way out has to be gone before the row can name a new one.
    if leaving is not None and not await reap_withdrawn_payload(
        session_factory, artifact_store, package_id, version, leaving
    ):
        raise _release_unavailable()
    release = await client.fetch(offer)
    digest = await asyncio.to_thread(lambda: hashlib.sha256(release.data).hexdigest())
    if release_digest is not None and release_digest != digest:
        raise PackageError(
            409, "pending_changed", "This app changed since you looked at it. Look again."
        )
    source = RemoteSource(
        origin=offer.package.origin,
        package_id=offer.package.remote_id,
        release_digest=offer.archive.sha256,
        publisher_name=offer.package.publisher_name,
        publisher_handle=offer.package.publisher_handle,
    )

    async def record(object_id: str) -> str | None:
        async with session_factory() as db:
            await lock_package(db, package_id)
            await _check_store_package_id(db, package_id, "federated")
            row = await db.get(PackageVersionRow, (package_id, version))
            if row is None or row.withdrawn_at is not None:
                # Again, for those that waited for the download together.
                await _check_import_limit(db, offer)
            if row is None:
                row = PackageVersionRow(
                    package_id=package_id,
                    version=version,
                    source="federated",
                    published_by=None,
                    visibility="everyone",
                    visibility_targets=[],
                )
                db.add(row)
            else:
                _check_remote_reuse(row, offer)
                if row.withdrawn_at is None:
                    # A concurrent import of the same release won.
                    return str(row.storage_ref)
                if row.storage_ref is not None:
                    raise _release_unavailable()
                # Nobody used it for a while. A newer Cognis may write the same archive
                # differently, so all that came from it is new too.
                row.withdrawn_at = None
            row.manifest = release.manifest
            row.content_hash = row.release_digest = digest
            row.created_at = _now()
            row.storage_ref = object_id
            row.size_bytes = len(release.data)
            row.released_at = _release_date(offer.version.released_at)
            row.capabilities = [item.model_dump(mode="json") for item in release.capabilities]
            row.executable = release.executable
            row.remote_source = source.model_dump(mode="json")
            await db.commit()
            return object_id

    await _store_release_payload(
        session_factory, artifact_store, package_id, version, release.data, record
    )
    async with session_factory() as db:
        row: PackageVersionRow | None = await db.get(PackageVersionRow, (package_id, version))
    assert row is not None
    return row


@dataclass(frozen=True)
class ReleaseBase:
    """The release a new version of a personal app is made from: the package's newest
    instance release then (``version`` None: it had none). It must still be the newest
    when the new version is recorded."""

    version: str | None
    release_digest: str | None


_RELEASE_CHANGED = "Another version of this app was published meanwhile. Try again."


def _source_elsewhere(head_id: str) -> PackageError:
    return PackageError(
        409,
        "source_elsewhere",
        "This app has its own source file. Release its next version from that source with "
        "package_release (an edited copy too: give it as source_artifact_id).",
        details={"source_artifact_id": head_id},
    )


async def _record_release(
    session_factory: Any,
    actor: str,
    report: ValidationReport,
    publisher_id: str,
    data: bytes,
    digest: str,
    object_id: str,
    visibility: str,
    targets: list[str],
    source_artifact_id: str,
) -> None:
    """Write the release row of a published archive in its own transaction."""
    async with session_factory() as db:
        await _insert_release(
            db,
            actor,
            report,
            publisher_id,
            data,
            digest,
            object_id,
            visibility,
            targets,
            source_artifact_id,
            base=None,
        )
        await db.commit()


async def _insert_release(
    db: Any,
    actor: str,
    report: ValidationReport,
    publisher_id: str,
    data: bytes,
    digest: str,
    object_id: str,
    visibility: str,
    targets: list[str],
    source_artifact_id: str,
    *,
    base: ReleaseBase | None,
) -> None:
    """Add the release row under the package fence in ``db``'s transaction, refusing a
    lost race; the caller commits.

    ``source_artifact_id`` is the archive revision it was published from: the source a
    later version of the package is made from. It is share-locked before the fence, as
    every writer of a reference to content locks it (Trash locks it exclusively), and must
    be live then (``release_changed`` otherwise: no release names a source that is gone
    or in Trash). For a personal (``local.*``) app that already has a source it must be
    a revision of that source lineage, decided here under the fence
    (``source_elsewhere``). With ``base`` the release the new version was made from must
    still be the newest one; a version another release took meanwhile is then
    ``release_changed`` too.
    """
    assert report.package_id is not None and report.version is not None
    package_id = report.package_id
    now = _now()
    await lock_content_rows(db, ArtifactRecordRow, [source_artifact_id], shared=True)
    await lock_package(db, package_id)
    rows = list(
        await db.scalars(
            sa.select(PackageVersionRow).where(PackageVersionRow.package_id == package_id)
        )
    )
    own = _newest_first(
        row for row in rows if row.source == "instance" and row.published_by == actor
    )
    if base is not None:
        made_from = (own[0].version, own[0].release_digest) if own else (None, None)
        if made_from != (base.version, base.release_digest):
            raise PackageError(409, "release_changed", _RELEASE_CHANGED)
    if any(row.version == report.version for row in rows):
        raise PackageError(409, "version_exists", "This version was already published.")
    newest = max((version_key(row.version) for row in rows), default=None)
    if newest is not None and version_key(report.version) <= newest:
        raise PackageError(
            409, "version_not_newer", "The version must be newer than every published one."
        )
    source = await db.get(ArtifactRecordRow, source_artifact_id, populate_existing=True)
    if source is None or not artifact_row_is_live(source):
        raise PackageError(409, "release_changed", _RELEASE_CHANGED)
    if package_id.startswith("local."):
        # One source per personal app, decided under the fence: a release whose archive
        # is outside the source the app got meanwhile (two first publishes) is refused.
        head = await source_head(db, actor, own)
        if head is not None and (source.lineage_id or source.artifact_id) != (
            head.lineage_id or head.artifact_id
        ):
            raise _source_elsewhere(head.artifact_id)
    # The actor's first publish stores their publisher ID. Concurrent first
    # publishes (other packages of the actor, or another person whose ID would
    # collide) are not serialized by this package's fence: insert idempotently on
    # any key, then require that the stored ID is the one validated against.
    insert = postgresql_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    await db.execute(
        insert(PackagePublisherRow)
        .values(publisher_id=publisher_id, user_email=actor, created_at=now)
        .on_conflict_do_nothing()
    )
    stored = await db.scalar(
        sa.select(PackagePublisherRow.publisher_id).where(PackagePublisherRow.user_email == actor)
    )
    if stored != publisher_id:
        raise PackageError(409, "publisher_changed", "Your publisher ID changed. Try again.")
    db.add(
        PackageVersionRow(
            package_id=package_id,
            version=report.version,
            source="instance",
            manifest=(await asyncio.to_thread(_manifest_raw, data)),
            content_hash=digest,
            created_at=now,
            release_digest=digest,
            storage_ref=object_id,
            published_by=actor,
            visibility=visibility,
            visibility_targets=targets,
            size_bytes=len(data),
            released_at=now,
            capabilities=[item.model_dump(mode="json") for item in report.capabilities],
            executable=report.executable,
            source_artifact_id=source_artifact_id,
        )
    )


def _newest_first(rows: Iterable[PackageVersionRow]) -> list[PackageVersionRow]:
    return sorted(rows, key=lambda row: version_key(row.version), reverse=True)


async def _own_releases(db: Any, actor: str, package_id: str) -> list[PackageVersionRow]:
    """The actor's own instance releases of a package, newest first."""
    return _newest_first(
        await db.scalars(
            sa.select(PackageVersionRow).where(
                PackageVersionRow.package_id == package_id,
                PackageVersionRow.source == "instance",
                PackageVersionRow.published_by == actor,
            )
        )
    )


async def source_head(
    db: Any, owner: str, releases: list[PackageVersionRow]
) -> ArtifactRecordRow | None:
    """The newest revision of a package's source lineage: that of the newest of
    ``releases`` (newest first) whose source is still a file of the owner.

    A lineage whose revisions are all in Trash is still the app's source: 409
    ``source_in_trash`` naming its newest revision, so nothing starts a second lineage
    while it can be restored. Only a lineage gone for good lets a release start anew.
    """
    from cognis.store.content_liveness import artifact_in_lineage
    from cognis.store.models import CONTENT_TRASHED_STATUS
    from cognis.store.queries import get_artifact_lineage_head

    for release in releases:
        record = (
            await db.get(ArtifactRecordRow, release.source_artifact_id)
            if release.source_artifact_id
            else None
        )
        if record is not None and record.owner_email == owner:
            lineage = record.lineage_id or record.artifact_id
            head: ArtifactRecordRow | None = await get_artifact_lineage_head(db, lineage)
            if head is not None:
                return head
            trashed = await db.scalar(
                sa.select(ArtifactRecordRow.artifact_id)
                .where(
                    artifact_in_lineage(lineage),
                    ArtifactRecordRow.status == CONTENT_TRASHED_STATUS,
                )
                .order_by(ArtifactRecordRow.revision.desc())
                .limit(1)
            )
            if trashed is not None:
                raise PackageError(
                    409,
                    "source_in_trash",
                    f"This app's source file ({trashed}) is in Trash. Restore it to "
                    "release a new version.",
                    details={"source_artifact_id": trashed},
                )
    return None


ADOPTING_STAYS_PRIVATE = (
    "An app that adopts your existing documents, data, workflows or schedules stays "
    "private: it names them."
)


async def publish_source(
    session_factory: Any,
    artifact_store: Any,
    actor: str,
    data: bytes,
    *,
    base: ReleaseBase,
    previous: str | None,
    visibility: str,
    targets: list[str],
) -> tuple[ValidationReport, str]:
    """Publish ``data`` as the next version of one of the actor's personal apps and write
    it as the next revision of the app's source, in one transaction: ``(report, source
    revision ID)``.

    ``previous`` is the source head the version was made from (None: a new source) and
    ``base`` the release it was made from; under the package fence that release must
    still be the newest (409 ``release_changed``), and a source head that moved fails
    the revision's own head check the same way. A failed publish leaves neither a
    release nor a source revision. A report with errors is 422 ``validation_failed``
    and writes nothing.
    """
    from cognis.core.artifact_revisions import write_artifact_document
    from cognis.core.packages.live import owner_actor
    from cognis.core.packages.validate import validate_archive
    from cognis.models.deliverable import ArtifactRevisionError

    async with session_factory() as db:
        targets = await _check_targets(db, actor, visibility, targets)
        publisher_id = await publisher_id_of(db, actor)
    # The version's order is decided under the package fence (``_insert_release``): a
    # version another release took since ``base`` is ``release_changed`` there, not a
    # validation error of a valid source.
    report = await asyncio.to_thread(validate_archive, data, publisher=publisher_id)
    if not report.ok:
        raise PackageError(
            422,
            "validation_failed",
            "The app did not pass the checks. Fix what the report lists and release again.",
            details={"report": report.model_dump(mode="json")},
        )
    assert report.package_id is not None and report.version is not None
    if visibility != "private" and _adopts(_manifest_raw(data)):
        raise PackageError(422, "invalid_visibility", ADOPTING_STAYS_PRIVATE)
    digest = hashlib.sha256(data).hexdigest()
    source_id = artifact_store.generate_id("art")
    written: list[str] = []

    async def record_row(object_id: str) -> str:
        async def release(db: Any, artifact_id: str, _created: bool) -> None:
            await _insert_release(
                db,
                actor,
                report,
                publisher_id,
                data,
                digest,
                object_id,
                visibility,
                targets,
                artifact_id,
                base=base,
            )

        try:
            # The owner's own file: Cognis writes it for them; its caller, package_release,
            # needs the owner's OK. A fixed revision ID lets a lost commit acknowledgement
            # keep the bytes a committed release names.
            source, _view = await write_artifact_document(
                session_factory=session_factory,
                artifact_store=artifact_store,
                actor=owner_actor(actor),
                content=data,
                filename=f"{report.package_id}.cognispkg",
                mime_type="application/zip",
                kind="file",
                purpose="user_artifact",
                supersedes=previous,
                transaction_participant=release,
                document_id=source_id,
            )
        except ArtifactRevisionError as exc:
            raise PackageError(
                409, "release_changed", _RELEASE_CHANGED, details={"reason": exc.code}
            ) from exc
        written.append(str(source.artifact_id))
        return object_id

    await _store_release_payload(
        session_factory, artifact_store, report.package_id, report.version, data, record_row
    )
    return report, written[0]


def _adopts(manifest: Any) -> bool:
    """Whether a raw manifest adopts existing objects in place (``adoption``)."""
    resources = manifest.get("resources") if isinstance(manifest, dict) else None
    return any(
        isinstance(item, dict) and ("adopt" in item or item.get("kind") == "data_artifact")
        for item in resources or []
    )


def _manifest_raw(data: bytes) -> dict[str, Any]:
    from cognis import json_codec as json
    from cognis.core.packages.manifest import MANIFEST_FILENAME

    raw: dict[str, Any] = json.loads(ZipPackageFiles(data).read_text(MANIFEST_FILENAME))
    return raw


async def _published_release(
    db: Any, actor: str, package_id: str, version: str
) -> PackageVersionRow:
    row: PackageVersionRow | None = await db.get(PackageVersionRow, (package_id, version))
    if row is None or row.source != "instance" or row.published_by != actor:
        raise PackageError(404, "package_not_found", "This app is not available.")
    return row


async def set_visibility(
    session_factory: Any,
    actor: str,
    package_id: str,
    version: str | None,
    visibility: str,
    targets: list[str],
) -> list[str]:
    """Change who sees one release's listing, or every unwithdrawn release of the actor's
    package (``version`` None), all of them or none; return the versions, newest first.

    A publisher action; audiences stay as they are. The releases are chosen, checked
    and changed under the package fence, so one published meanwhile is not missed.
    """
    async with session_factory() as db:
        await lock_package(db, package_id)
        if version is not None:
            rows = [await _published_release(db, actor, package_id, version)]
        else:
            rows = sorted(
                await db.scalars(
                    sa.select(PackageVersionRow).where(
                        PackageVersionRow.package_id == package_id,
                        PackageVersionRow.source == "instance",
                        PackageVersionRow.published_by == actor,
                        PackageVersionRow.withdrawn_at.is_(None),
                    )
                ),
                key=lambda item: version_key(item.version),
                reverse=True,
            )
            if not rows:
                raise PackageError(404, "package_not_found", "This app is not available.")
        if visibility != "private" and any(_adopts(row.manifest) for row in rows):
            raise PackageError(422, "invalid_visibility", ADOPTING_STAYS_PRIVATE)
        checked = await _check_targets(db, actor, visibility, targets)
        for row in rows:
            row.visibility = visibility
            row.visibility_targets = checked
        changed = [str(row.version) for row in rows]
        await end_empty_offer(db, package_id)
        await db.commit()
        return changed


def offerable() -> list[sa.ColumnElement[bool]]:
    """Match the releases that may be offered to other instances: made here, and hidden from
    nobody here (spec 08, 13.2)."""
    return [
        PackageVersionRow.source == "instance",
        PackageVersionRow.visibility == "everyone",
        PackageVersionRow.withdrawn_at.is_(None),
    ]


async def end_empty_offer(db: Any, package_id: str) -> None:
    """End the offer of a package that not everyone here can see any more.

    Runs under the package fence, in the transaction of the change that took a release away.
    Showing the package to everyone again later does not offer it again.
    """
    await db.flush()
    left = await db.scalar(
        sa.select(sa.func.count()).where(PackageVersionRow.package_id == package_id, *offerable())
    )
    if not left:
        await db.execute(sa.delete(PackageOfferRow).where(PackageOfferRow.package_id == package_id))


async def withdraw(session_factory: Any, actor: str, package_id: str, version: str) -> None:
    """Tombstone a release: hidden, no new installs, never published again.

    Refused (409 ``version_in_use``) while an audience accepts or awaits it, a
    configuration is pinned to it, or a pending or applying plan targets it.
    """
    now = _now()
    async with session_factory() as db:
        await lock_package(db, package_id)
        row = await _published_release(db, actor, package_id, version)
        if row.withdrawn_at is not None:
            return
        audiences = await db.scalar(
            sa.select(sa.func.count()).where(
                PackageAudienceRow.package_id == package_id,
                PackageAudienceRow.removed_at.is_(None),
                sa.or_(
                    PackageAudienceRow.version == version,
                    PackageAudienceRow.pending_version == version,
                ),
            )
        )
        configurations = await db.scalar(
            sa.select(sa.func.count()).where(
                PackageConfigurationRow.package_id == package_id,
                PackageConfigurationRow.package_version == version,
                PackageConfigurationRow.status != "removed",
            )
        )
        plans = await db.scalar(
            sa.select(sa.func.count()).where(
                PackagePlanRow.package_id == package_id,
                PackagePlanRow.package_version == version,
                sa.or_(
                    PackagePlanRow.status == "applying",
                    (PackagePlanRow.status == "pending") & (PackagePlanRow.expires_at > now),
                ),
            )
        )
        if audiences or configurations or plans:
            raise PackageError(
                409,
                "version_in_use",
                "People or setups still use this version.",
                details={
                    "audiences": int(audiences or 0),
                    "configurations": int(configurations or 0),
                    "plans": int(plans or 0),
                },
            )
        row.withdrawn_at = now
        await end_empty_offer(db, package_id)
        await db.commit()


async def export(
    session_factory: Any,
    artifact_store: Any,
    actor: str,
    package_id: str,
    version: str | None,
    *,
    agent_id: str | None = None,
) -> tuple[str, str]:
    """The source of a release as a file of the caller: ``(artifact_id, version)``.

    ``version`` None is the newest release the caller sees. The publisher's own release
    gives its source revision itself (the exact archive it was published from) while
    the caller can still read it; otherwise the archive is written to a new artifact the
    caller owns. Importing the file again is ``package_release``.
    """
    from cognis.core.artifact_access import artifact_row_unavailable, readable_artifact_ids
    from cognis.core.artifact_revisions import ContentActor, write_artifact_document
    from cognis.store.document_people import person_may_read_document

    async with session_factory() as db:
        rows: list[PackageVersionRow] = list(
            await db.scalars(
                sa.select(PackageVersionRow).where(
                    PackageVersionRow.package_id == package_id,
                    *([PackageVersionRow.version == version] if version is not None else []),
                    # Fetched releases are for Cognis Store or the instance they came from to
                    # distribute, not for this one (C3).
                    PackageVersionRow.source == "instance",
                )
            )
        )
        visible = [row for row in rows if await release_visible_to(db, row, "user", actor)]
        if version is None:
            visible = [row for row in visible if row.withdrawn_at is None] or visible
        row = max(visible, key=lambda item: version_key(item.version), default=None)
        if row is None:
            raise PackageError(404, "package_not_found", "This app is not available.")
        source = (
            await db.get(ArtifactRecordRow, row.source_artifact_id)
            if row.published_by == actor and row.source_artifact_id
            else None
        )
        # A revision never changes: it holds the bytes the release was published from.
        if source is not None and (source.owner_email != actor or artifact_row_unavailable(source)):
            source = None
        if source is not None:
            readable = (
                source.artifact_id
                in await readable_artifact_ids(
                    db, [source.artifact_id], owner_email=actor, agent_id=agent_id
                )
                if agent_id is not None
                else await person_may_read_document(db, source, actor)
            )
            if readable:
                return str(source.artifact_id), str(row.version)
    data = await verified_archive(artifact_store, row)
    record, _view = await write_artifact_document(
        session_factory=session_factory,
        artifact_store=artifact_store,
        actor=ContentActor(actor, agent_id, None, None, human=agent_id is None),
        content=data,
        filename=release_filename(package_id, row.version),
        mime_type="application/zip",
        kind="file",
        purpose="user_artifact",
    )
    return str(record.artifact_id), str(row.version)
