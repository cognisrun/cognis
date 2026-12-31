"""The packages that people here offer to instances that this one trusts (spec 08, 13.2).

A publisher switches the offer of a package on. What is offered then follows from its
releases whenever somebody asks: those that everyone here can see and that were not
withdrawn. So whatever hides a release here hides it elsewhere with the next request.

An instance that is not trusted gets the answers of one that offers nothing, before the
database is asked about any package.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections import OrderedDict, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa

from cognis import json_codec as json
from cognis.core.federation.identity import FederatedHandle, InstanceOrigin, origin_authority
from cognis.core.federation.package_api import (
    MAX_DESCRIPTION_LENGTH,
    MAX_LANGUAGES,
    MAX_NOTES_LENGTH,
    MAX_OFFER_BYTES,
    MAX_OFFERED_PACKAGES,
    MAX_OFFERED_VERSIONS,
    PackageListing,
)
from cognis.core.federation.profiles import public_name
from cognis.core.packages.files import PackageFiles
from cognis.core.packages.locales import listing_text, package_catalogs
from cognis.core.packages.manifest import (
    LoadedPackage,
    changelog_sections,
    store_media_limit,
)
from cognis.core.packages.planner import PackageError
from cognis.core.packages.releases import (
    load_release,
    offerable,
    verified_archive,
    version_key,
)
from cognis.core.workflow_step_scope import GRANTING_ORIGINS
from cognis.store.models import PackageOfferRow, PackageVersionRow, User
from cognis.store.package_fences import lock_package
from cognis.store.usernames import lock_username

if TYPE_CHECKING:
    from cognis.core.federation.service import FederationService

logger = logging.getLogger(__name__)

# As many as one listing can hold, so that answering the next question unpacks nothing.
_CACHED_RELEASES = MAX_OFFERED_PACKAGES * MAX_OFFERED_VERSIONS


@dataclass(frozen=True)
class _OfferedRelease:
    """A release as the listing describes it, and where its pictures are in the archive."""

    version: dict[str, Any]
    kind: str
    media: dict[str, str]


class PackageOffers:
    """Switches offers on and off, and answers other instances."""

    def __init__(
        self, session_factory: Any, artifact_store: Any, federation: FederationService | None
    ) -> None:
        """Without ``federation`` nothing is offered and nothing can be."""
        self._factory = session_factory
        self._artifact_store = artifact_store
        self._federation = federation
        # By release digest: a release never changes, and describing one unpacks it.
        self._described: OrderedDict[str, _OfferedRelease] = OrderedDict()

    async def available(self) -> bool:
        """Whether this instance federates, so that offering means something."""
        return self._federation is not None and (await self._federation.policy.read()).active

    # --- The publisher's decision ---

    async def is_offered(self, package_id: str) -> bool:
        """Whether the publisher offers the package."""
        async with self._factory() as db:
            return await db.get(PackageOfferRow, package_id) is not None

    async def offered_by(self, owner: str) -> list[str]:
        """The IDs of the packages that a person offers."""
        async with self._factory() as db:
            return list(
                await db.scalars(
                    sa.select(PackageOfferRow.package_id)
                    .where(PackageOfferRow.offered_by == owner)
                    .order_by(PackageOfferRow.package_id)
                )
            )

    async def set_offered(
        self,
        actor: str,
        package_id: str,
        offered: bool,
        *,
        agent_id: str | None = None,
        creation_origin: str | None = None,
    ) -> None:
        """Offer a package of the actor's to trusted instances, or end that.

        Offering sends the package out of this instance, so it is the publisher's own
        decision like getting an app: an agent needs a turn that carries it. Ending needs
        nothing of that. 404 for everything that the actor did not publish here.
        """
        from cognis.core.packages.service import caller_origin

        if offered:
            if not await self.available():
                raise PackageError(
                    409,
                    "federation_inactive",
                    "This Cognis isn't connected to other Cognis instances.",
                )
            if caller_origin(agent_id, creation_origin) not in GRANTING_ORIGINS:
                raise PackageError(
                    403,
                    "consent_required",
                    "Only you can offer this app to other Cognis instances. "
                    "Open it in the store to do it.",
                )
        async with self._factory() as db:
            if offered:
                # The listing names the publisher, so the username stays from now on (4.1).
                # The account comes before the package fence, as when an account is deleted.
                await lock_username(db, actor)
            await lock_package(db, package_id)
            releases = list(
                await db.scalars(
                    sa.select(PackageVersionRow).where(
                        PackageVersionRow.package_id == package_id,
                        PackageVersionRow.source == "instance",
                        PackageVersionRow.published_by == actor,
                    )
                )
            )
            if not releases:
                raise PackageError(404, "package_not_found", "This app is not available.")
            existing = await db.get(PackageOfferRow, package_id)
            if not offered:
                if existing is not None:
                    await db.delete(existing)
            elif not any(
                row.visibility == "everyone" and row.withdrawn_at is None for row in releases
            ):
                raise PackageError(
                    409,
                    "not_visible_to_everyone",
                    "Let everyone in this Cognis see the app first.",
                )
            elif existing is None:
                db.add(
                    PackageOfferRow(
                        package_id=package_id, offered_by=actor, offered_at=datetime.now(UTC)
                    )
                )
            await db.commit()

    # --- Answers to other instances ---

    async def _trusts(self, reader: InstanceOrigin) -> bool:
        return self._federation is not None and (await self._federation.policy.read()).trusts(
            reader
        )

    async def listing(self, reader: InstanceOrigin) -> bytes:
        """The packages offered to ``reader``, as JSON. For one that is not trusted: none.

        Newest first. Of a longer offer, the first ones that fit are listed.
        """
        packages: list[dict[str, Any]] = []
        if await self._trusts(reader):
            packages = await self._offered()
        return PackageListing(packages=packages).model_dump_json().encode()

    async def _offered(self) -> list[dict[str, Any]]:
        assert self._federation is not None and self._federation.runtime is not None
        host = origin_authority(self._federation.runtime.local.origin)
        async with self._factory() as db:
            rows = (
                await db.execute(
                    sa.select(PackageVersionRow, User)
                    .join(
                        PackageOfferRow, PackageOfferRow.package_id == PackageVersionRow.package_id
                    )
                    .join(User, User.email == PackageOfferRow.offered_by)
                    .where(
                        *offerable(),
                        PackageVersionRow.published_by == PackageOfferRow.offered_by,
                        User.is_active.is_(True),
                        User.username.is_not(None),
                    )
                )
            ).all()
        by_package: defaultdict[str, list[PackageVersionRow]] = defaultdict(list)
        publishers: dict[str, User] = {}
        for release, publisher in rows:
            by_package[release.package_id].append(release)
            publishers[release.package_id] = publisher
        for releases in by_package.values():
            releases.sort(key=lambda row: version_key(row.version), reverse=True)
        newest_first = sorted(
            by_package, key=lambda item: (by_package[item][0].created_at, item), reverse=True
        )
        packages: list[dict[str, Any]] = []
        room = MAX_OFFER_BYTES - 1024
        for package_id in newest_first:
            described = [
                found
                for release in by_package[package_id][:MAX_OFFERED_VERSIONS]
                if (found := await self._describe(release)) is not None
            ]
            if not described:
                continue
            publisher = publishers[package_id]
            assert publisher.username is not None
            package = {
                "id": package_id,
                "publisher": package_id.rpartition(".")[0],
                "kind": described[0].kind,
                "offered_by": {
                    "handle": str(FederatedHandle(publisher.username, host)),
                    "name": public_name(publisher),
                },
                "versions": [item.version for item in described],
            }
            room -= len(json.dumps(package).encode()) + 1
            if room < 0 or len(packages) == MAX_OFFERED_PACKAGES:
                logger.warning(
                    "not every offered package fits into the listing offered=%d listed=%d",
                    len(newest_first),
                    len(packages),
                )
                break
            packages.append(package)
        return packages

    async def _describe(self, row: PackageVersionRow) -> _OfferedRelease | None:
        """A release for the listing, or None when its archive cannot be read any more."""
        digest = str(row.release_digest)
        found = self._described.get(digest)
        if found is None:
            try:
                package, _ = await load_release(
                    self._factory, self._artifact_store, row.package_id, row.version
                )
            except (PackageError, OSError) as exc:
                logger.warning(
                    "offered package cannot be read package_id=%s version=%s category=%s",
                    row.package_id,
                    row.version,
                    type(exc).__name__,
                )
                return None
            found = await asyncio.to_thread(_describe, package, row)
            self._described[digest] = found
            while len(self._described) > _CACHED_RELEASES:
                self._described.popitem(last=False)
        return found

    async def _release(
        self, reader: InstanceOrigin, package_id: str, version: str
    ) -> PackageVersionRow | None:
        """A release that is offered to ``reader`` at this moment."""
        if not await self._trusts(reader):
            return None
        async with self._factory() as db:
            row: PackageVersionRow | None = await db.scalar(
                sa.select(PackageVersionRow)
                .join(PackageOfferRow, PackageOfferRow.package_id == PackageVersionRow.package_id)
                .join(User, User.email == PackageOfferRow.offered_by)
                .where(
                    *offerable(),
                    PackageVersionRow.package_id == package_id,
                    PackageVersionRow.version == version,
                    PackageVersionRow.published_by == PackageOfferRow.offered_by,
                    User.is_active.is_(True),
                )
            )
        return row

    async def archive(self, reader: InstanceOrigin, package_id: str, version: str) -> bytes | None:
        """The archive of an offered release. None for everything else, whatever the reason."""
        row = await self._release(reader, package_id, version)
        return None if row is None else await verified_archive(self._artifact_store, row)

    async def media(
        self, reader: InstanceOrigin, package_id: str, version: str, name: str
    ) -> bytes | None:
        """A picture of an offered release by its name in the listing, or None."""
        row = await self._release(reader, package_id, version)
        described = None if row is None else await self._describe(row)
        if described is None or (path := described.media.get(name)) is None:
            return None
        package, _ = await load_release(self._factory, self._artifact_store, package_id, version)
        return package.files.read_bytes(path, store_media_limit(path, "screenshot"))


def _describe(package: LoadedPackage, row: PackageVersionRow) -> _OfferedRelease:
    """Describe a release like an entry of the Cognis Store index (blocking)."""
    manifest, store = package.manifest, package.manifest.store
    assert store is not None  # The validator asks for it.
    names: dict[str, str] = {}
    media: dict[str, dict[str, Any]] = {}

    def add(path: str) -> str:
        """List a picture under a name that any path may hold: its digest and type."""
        content = package.files.read_bytes(path, store_media_limit(path, "screenshot"))
        digest = hashlib.sha256(content).hexdigest()
        name = f"{digest[:32]}{Path(path).suffix.lower()}"
        names[name] = path
        media[name] = {"sha256": digest, "size": len(content)}
        return name

    listing: dict[str, Any] = {
        "tagline": store.tagline,
        "category": store.category,
        "keywords": store.keywords,
        "icon": add(store.icon),
        "banner": add(store.banner) if store.banner is not None else None,
        "screenshots": [
            {"src": add(image.src), "caption": image.caption} for image in store.screenshots
        ],
        "homepage": store.homepage,
        "support": store.support,
        "source": store.source,
    }
    return _OfferedRelease(
        version={
            "version": manifest.version,
            "released_at": row.released_at.date().isoformat() if row.released_at else None,
            "requires_cognis": manifest.requires_cognis,
            "archive": {"sha256": row.release_digest, "size": row.size_bytes},
            "name": manifest.name,
            "summary": manifest.summary,
            "store": listing,
            "media": media,
            "description_md": _text(package.files, manifest.description_asset),
            "notes_md": _notes(package)[:MAX_NOTES_LENGTH],
            "license": manifest.license,
            "i18n": _translations(package),
        },
        kind="app" if manifest.app is not None else "skill",
        media=names,
    )


def _text(files: PackageFiles, path: str | None) -> str:
    return files.read_text(path)[:MAX_DESCRIPTION_LENGTH] if path is not None else ""


def _notes(package: LoadedPackage) -> str:
    path = package.manifest.changelog_asset
    sections = changelog_sections(package.read_asset(path)) if path is not None else []
    return next(
        (notes for version, _, notes in sections if version == package.manifest.version), ""
    )


def _translations(package: LoadedPackage) -> dict[str, Any]:
    catalogs = package_catalogs(package.manifest, package.files)
    found = {}
    for tag in (catalogs.tags if catalogs is not None else [])[:MAX_LANGUAGES]:
        text = listing_text(package.manifest, package.files, tag)
        assert text is not None
        found[tag] = {
            "name": text.name,
            "tagline": text.tagline,
            "description_md": text.description_md[:MAX_DESCRIPTION_LENGTH]
            if text.description_md is not None
            else None,
            "captions": text.captions,
        }
    return found
