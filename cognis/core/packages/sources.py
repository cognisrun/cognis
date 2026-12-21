"""An app's package source: one artifact lineage that every new version goes through.

The source of a personal app is its package directory as one ``.cognispkg`` archive, a
file of its owner whose revisions are the app's versions (``package_versions.
source_artifact_id`` names the revision each release came from). There are three equal
ways to work on it, and all of them end in :func:`release_package`:

- in place (``files``: text files written over the current source);
- export (:func:`cognis.core.packages.releases.export`), edit anywhere, import
  (``source_artifact_id``);
- git, for Store or shared apps, which publishes the archive the same way.

A release validates the source, writes it as the next revision of the lineage,
publishes an owner-only version, moves the owner's audience to it and plans an update
for each of the owner's setups. It never applies: the owner reviews each plan.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa

from cognis.api.package_models import (
    PackagePlanRequest,
    PackageReleasePlan,
    PackageReleaseRequest,
    PackageReleaseResult,
)
from cognis.core.packages.audiences import require_consent
from cognis.core.packages.files import (
    MAX_ENTRY_BYTES,
    MAX_PACKAGE_BYTES,
    PackageFileError,
    ZipPackageFiles,
    pack_archive,
)
from cognis.core.packages.manifest import MANIFEST_FILENAME
from cognis.core.packages.planner import PackageError
from cognis.core.packages.releases import (
    ReleaseBase,
    publish_source,
    source_head,
    verified_archive,
    version_key,
)
from cognis.store.models import (
    ArtifactRecordRow,
    PackageConfigurationRow,
    PackageVersionRow,
)

SOURCE_MIME = "application/zip"
_CHANGELOG = "CHANGELOG.md"


def _now() -> datetime:
    return datetime.now(UTC)


# -- package files ------------------------------------------------------------------------


def archive_files(data: bytes, path: str = "source") -> dict[str, bytes]:
    """Every file of a package archive, read within the package limits."""
    if len(data) > MAX_PACKAGE_BYTES:
        raise PackageError(413, "archive_too_large", "The app archive is larger than 20 MB.")
    try:
        files = ZipPackageFiles(data)
        return {name: files.read_bytes(name, MAX_ENTRY_BYTES) for name in files.list()}
    except PackageFileError as exc:
        raise PackageError(
            422,
            "source_invalid",
            "The app's source could not be read.",
            details={"path": exc.path or path, "message": str(exc)},
        ) from exc


def _manifest(files: dict[str, bytes]) -> dict[str, Any]:
    try:
        raw = json.loads(files[MANIFEST_FILENAME].decode("utf-8"))
    except (KeyError, UnicodeDecodeError, ValueError) as exc:
        raise PackageError(
            422,
            "source_invalid",
            f"The source needs a valid {MANIFEST_FILENAME}.",
            details={"path": MANIFEST_FILENAME},
        ) from exc
    if not isinstance(raw, dict):
        raise PackageError(
            422,
            "source_invalid",
            f"The source needs a valid {MANIFEST_FILENAME}.",
            details={"path": MANIFEST_FILENAME},
        )
    return raw


def _dump(manifest: dict[str, Any]) -> bytes:
    return (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode()


def _with_manifest(files: dict[str, bytes], **changes: str) -> dict[str, bytes]:
    """The files with manifest fields changed; the manifest is written as JSON again."""
    manifest = _manifest(files)
    if all(manifest.get(key) == value for key, value in changes.items()):
        return files
    return {**files, MANIFEST_FILENAME: _dump({**manifest, **changes})}


def _with_changelog(files: dict[str, bytes], version: str, note: str) -> dict[str, bytes]:
    """Add a changelog section for ``version`` when the source has none (validation needs one)."""
    from cognis.core.packages.manifest import changelog_sections

    path = str(_manifest(files).get("changelog_asset") or _CHANGELOG)
    try:
        text = files[path].decode("utf-8") if path in files else "# Changelog\n"
    except UnicodeDecodeError:
        return files  # reported by validation
    if any(item == version for item, _, _ in changelog_sections(text)):
        return files
    lines = text.splitlines(keepends=True)
    at = 1 if lines and lines[0].startswith("# ") else 0
    head = "".join(lines[:at])
    if head and not head.endswith("\n"):
        head += "\n"
    section = f"\n## [{version}] - {_now().date().isoformat()}\n\n- {note}\n"
    rest = "".join(lines[at:])
    return {**files, path: (head + section + ("\n" + rest.lstrip("\n") if rest else "")).encode()}


def _overlay(files: dict[str, bytes], changes: dict[str, str | None]) -> dict[str, bytes]:
    """Text files written over a source; None deletes a file."""
    from cognis.core.packages.files import _zip_path

    merged = dict(files)
    for raw_path, text in changes.items():
        try:
            path = _zip_path(raw_path)
        except PackageFileError as exc:
            raise PackageError(422, "source_invalid", str(exc), details={"path": raw_path}) from exc
        if text is None:
            merged.pop(path, None)
        else:
            merged[path] = text.encode("utf-8")
    return merged


# -- the source lineage -------------------------------------------------------------------


async def own_releases(db: Any, owner: str, package_id: str) -> list[PackageVersionRow]:
    """The owner's own instance releases of a package, newest first.

    Only the publisher releases a package: another person's package, a Store or bundled
    package, and one that does not exist all give 404.
    """
    rows = sorted(
        await db.scalars(
            sa.select(PackageVersionRow).where(
                PackageVersionRow.package_id == package_id,
                PackageVersionRow.source == "instance",
            )
        ),
        key=lambda row: version_key(row.version),
        reverse=True,
    )
    if not rows or any(row.published_by != owner for row in rows):
        raise PackageError(
            404, "package_not_found", "Only your own apps can get a new version from you."
        )
    return rows


async def _current_files(service: Any, releases: list[PackageVersionRow]) -> dict[str, bytes]:
    """The package's current source: the files of its newest release (what its source
    held when it was published; a revision a failed release left is not a version)."""
    return archive_files(await verified_archive(service.runtime.artifact_store, releases[0]))


async def _readable_archive(
    service: Any, owner: str, artifact_id: str, agent_id: str | None
) -> bytes:
    """An archive the caller can read, as ``releases.publish`` reads one."""
    from cognis.core.artifact_access import artifact_row_unavailable, readable_artifact_ids
    from cognis.store.document_people import person_may_read_document

    async with service.factory() as db:
        record = await db.get(ArtifactRecordRow, artifact_id)
        if agent_id is not None:
            readable = artifact_id in await readable_artifact_ids(
                db, [artifact_id], owner_email=owner, agent_id=agent_id
            )
        else:
            readable = (
                record is not None
                and not artifact_row_unavailable(record)
                and await person_may_read_document(db, record, owner)
            )
    if record is None or not readable:
        raise PackageError(404, "artifact_not_found", "This file could not be found.")
    if record.size_bytes > MAX_PACKAGE_BYTES:
        raise PackageError(413, "archive_too_large", "The app archive is larger than 20 MB.")
    data, _ = await service.runtime.artifact_store.async_load(
        record.namespace, record.object_id, record.filename
    )
    return bytes(data)


# -- release ------------------------------------------------------------------------------


def _next_version(existing: list[str], manifest: dict[str, Any], requested: str | None) -> str:
    """The requested version; else the source's own when newer than every release; else
    the next patch version."""
    newest = max((version_key(item) for item in existing), default=(0, 0, 0))
    if requested is not None:
        return requested
    own = manifest.get("version")
    if isinstance(own, str):
        try:
            if version_key(own) > newest and len(version_key(own)) == 3:
                return own
        except ValueError:
            pass
    major, minor, patch = (list(newest) + [0, 0, 0])[:3]
    return f"{major}.{minor}.{patch + 1}"


async def _publish(
    service: Any,
    owner: str,
    archive: bytes,
    base: _Base | None,
    *,
    visibility: str,
    targets: list[str],
) -> tuple[str, str]:
    """Publish the next version and write its source revision in one transaction
    (``releases.publish_source``): ``(source_artifact_id, release_digest)``. ``base`` is
    what the version was made from (None: a new package)."""
    newest = base.releases[0] if base is not None and base.releases else None
    report, source_id = await publish_source(
        service.factory,
        service.runtime.artifact_store,
        owner,
        archive,
        base=ReleaseBase(
            newest.version if newest else None, newest.release_digest if newest else None
        ),
        previous=base.head if base is not None else None,
        visibility=visibility,
        targets=targets,
    )
    return source_id, str(report.release_digest)


async def _setup_plans(
    service: Any,
    owner: str,
    package_id: str,
    *,
    agent_id: str | None,
    creation_origin: str | None,
) -> list[PackageReleasePlan]:
    """An update plan for each of the owner's live setups of the package, none applied."""
    async with service.factory() as db:
        configurations = list(
            await db.scalars(
                sa.select(PackageConfigurationRow.configuration_id)
                .where(
                    PackageConfigurationRow.owner_email == owner,
                    PackageConfigurationRow.package_id == package_id,
                    PackageConfigurationRow.status != "removed",
                )
                .order_by(PackageConfigurationRow.created_at)
            )
        )
    plans = []
    for configuration_id in configurations:
        try:
            plan = await service.create_plan(
                owner,
                PackagePlanRequest(
                    package_id=package_id, action="configure", configuration_id=configuration_id
                ),
                created_by_agent_id=agent_id,
                creation_origin=creation_origin,
            )
        except PackageError as exc:
            plans.append(
                PackageReleasePlan(
                    configuration_id=configuration_id, error=exc.code, message=exc.message
                )
            )
        else:
            plans.append(PackageReleasePlan(configuration_id=configuration_id, plan=plan))
    return plans


@dataclass(frozen=True)
class _Base:
    """What a release is made from: the package's releases and its source head then."""

    releases: list[PackageVersionRow]
    head: str | None


async def _base(service: Any, owner: str, package_id: str) -> _Base:
    async with service.factory() as db:
        releases = await own_releases(db, owner, package_id)
        head = await source_head(db, owner, releases)
    return _Base(releases, head.artifact_id if head is not None else None)


async def _release(
    service: Any,
    owner: str,
    package_id: str,
    files: dict[str, bytes],
    base: _Base,
    *,
    requested_version: str | None,
    note: str,
    agent_id: str | None,
    creation_origin: str | None,
) -> PackageReleaseResult:
    releases = base.releases
    async with service.factory() as db:
        existing = list(
            await db.scalars(
                sa.select(PackageVersionRow.version).where(
                    PackageVersionRow.package_id == package_id
                )
            )
        )
    newest = releases[0]
    manifest = _manifest(files)
    if manifest.get("id") != package_id:
        raise PackageError(
            422,
            "source_mismatch",
            f"This source is for another app ({manifest.get('id')!r}); its id must be "
            f"{package_id!r}.",
            details={"path": MANIFEST_FILENAME},
        )
    version = _next_version(existing, manifest, requested_version)
    files = _with_changelog(_with_manifest(files, version=version), version, note)
    archive = pack_archive(files)
    source_id, digest = await _publish(
        service,
        owner,
        archive,
        base,
        visibility=newest.visibility,
        targets=list(newest.visibility_targets or []),
    )
    changes = await service.store.update(
        owner, package_id, version, agent_id=agent_id, creation_origin=creation_origin
    )
    waiting = any(change.pending_version == version for change in changes)
    plans = (
        []
        if waiting
        else await _setup_plans(
            service, owner, package_id, agent_id=agent_id, creation_origin=creation_origin
        )
    )
    return PackageReleaseResult(
        package_id=package_id,
        version=version,
        release_digest=digest,
        source_artifact_id=source_id,
        waiting_for_ok=waiting,
        plans=plans,
    )


async def release_package(
    service: Any,
    owner: str,
    request: PackageReleaseRequest,
    *,
    agent_id: str | None = None,
    creation_origin: str | None = None,
) -> PackageReleaseResult:
    """Release the next version of one of the owner's apps; plan, never apply.

    Nothing is written when the source does not validate.
    """
    # A release moves the owner's setups to new code: the owner decides, as for Get.
    require_consent(agent_id, creation_origin)
    if (request.source_artifact_id is None) == (request.files is None):
        raise PackageError(
            422, "invalid_request", "Give the source as source_artifact_id or as files."
        )
    base = await _base(service, owner, request.package_id)
    if request.source_artifact_id is not None:
        files = archive_files(
            await _readable_archive(service, owner, request.source_artifact_id, agent_id)
        )
    else:
        files = _overlay(await _current_files(service, base.releases), request.files or {})
    return await _release(
        service,
        owner,
        request.package_id,
        files,
        base,
        requested_version=request.version,
        note="Released from your source.",
        agent_id=agent_id,
        creation_origin=creation_origin,
    )
