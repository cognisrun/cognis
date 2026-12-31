"""The packages that trusted instances offer (spec 08, section 13.2).

The Store reads copies, which are asked for again in the background, so an instance that
does not answer delays nobody. A copy only says what to show. Before anything is installed,
updated or accepted, the instance is asked again (:meth:`InstanceCatalogs.offer`).

This is the only code that asks other instances for packages, and it asks as this instance:
nobody there learns for whom. What they answer is foreign text and foreign bytes. A listing
is cleaned before it is kept, a file is checked against the listing before it is opened, and
what an app can do is read from its archive here, never from the listing.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections import OrderedDict, defaultdict
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final, Literal

from prometheus_client import Counter
from sqlalchemy import and_, delete, or_, select, update

from cognis import json_codec as json
from cognis.core.federation.foreign_work import foreign_work
from cognis.core.federation.identity import (
    InstanceOrigin,
    handle_origin,
    origin_authority,
    parse_handle,
)
from cognis.core.federation.instances import as_utc, dialect_insert, utc_now
from cognis.core.federation.package_api import (
    ARCHIVE_TARGET,
    MAX_DESCRIPTION_LENGTH,
    MAX_LANGUAGES,
    MAX_NOTES_LENGTH,
    MAX_OFFER_BYTES,
    MAX_OFFERED_VERSIONS,
    MAX_VERSION_LENGTH,
    MEDIA_TARGET,
    PACKAGES_PATH,
    OfferedPackage,
    PackageListing,
)
from cognis.core.federation.text import MAX_NAME_LENGTH, clean_line
from cognis.core.federation.tokens import INSTANCE_SUBJECT
from cognis.core.federation.transport import FederationResponse, FederationUnreachableError
from cognis.core.federation.wire import MAX_CONTENT_VALUES, load_json_object
from cognis.core.packages.federated_release import (
    FEDERATED_PUBLISHER,
    MAX_ID_LENGTH,
    OFFERED_ID,
    AdaptedRelease,
    adapt_release,
    federated_package_id,
    unusable,
)
from cognis.core.packages.files import MAX_PACKAGE_BYTES
from cognis.core.packages.manifest import store_media_limit
from cognis.core.packages.planner import PackageError
from cognis.core.packages.store_client import (
    IndexArchive,
    IndexPackage,
    IndexVersion,
    MediaKind,
    requires_newer_cognis,
)
from cognis.store.federation_models import FederationPackageCatalogRow

if TYPE_CHECKING:
    from cognis.core.federation.service import FederationService

logger = logging.getLogger(__name__)

# How old a copy may be before somebody who opens the Store causes the next question. An
# instance that did not answer is asked again sooner.
ASK_AGAIN_AFTER: Final = timedelta(minutes=5)
RETRY_AFTER: Final = timedelta(minutes=1)
# After this long without an answer, what an instance offered is not shown any more.
COPY_LIFETIME: Final = timedelta(days=7)
_CONCURRENT_READS = 8
_LISTING_TIMEOUT_SECONDS = 20.0
_ARCHIVE_TIMEOUT_SECONDS = 60.0
# What one controller remembers of archives that it read to show what they can do.
_INSPECTED_RELEASES = 128
_INSPECTION_BYTES = 64 * 1024
# Pictures kept in memory, so the other instance does not see every look at the Store.
_PICTURE_BYTES = 16 * 1024**2

LISTING_READS = Counter(
    "cognis_federation_package_listing_reads_total",
    "Package listings of trusted instances by the outcome of reading them",
    ["outcome"],
)

InstanceStatus = Literal["ok", "unreachable", "loading"]


@dataclass(frozen=True)
class RemotePackage:
    """A package that another instance offers, as a package of this one."""

    origin: InstanceOrigin
    # Its ID there. ``entry`` has the one here, and claims no capabilities.
    remote_id: str
    publisher_name: str
    publisher_handle: str
    entry: IndexPackage
    # Whether the instance answered when it was asked last.
    answering: bool = True

    @property
    def instance(self) -> str:
        """The instance as people read it."""
        return origin_authority(self.origin)


@dataclass(frozen=True)
class RemoteOffer:
    """A version that another instance offers at this moment and that can be installed here."""

    package: RemotePackage
    version: IndexVersion
    archive: IndexArchive

    def mismatch(self) -> PackageError:
        """The refusal of something that is not what the instance listed."""
        return PackageError(
            409, "store_mismatch", f"The app doesn't match what {self.package.instance} listed."
        )


@dataclass(frozen=True)
class InstanceCatalog:
    """What one trusted instance offers, as far as this instance knows."""

    origin: InstanceOrigin
    status: InstanceStatus
    packages: list[RemotePackage]
    # Whether it is being asked at this moment, so that a look soon can show more.
    asking: bool


@dataclass(frozen=True)
class InspectedRelease:
    """What an archive of another instance can do, read from it here."""

    release_digest: str
    size_bytes: int
    capabilities: list[dict[str, Any]]
    executable: bool
    install_blocked: Literal["requires_cognis"] | None
    requires_cognis: str | None


def _not_offered(origin: InstanceOrigin | None = None) -> PackageError:
    instance = origin_authority(origin) if origin is not None else None
    return PackageError(
        409,
        "not_offered",
        f"{instance or 'No trusted Cognis instance'} doesn't offer this version.",
        details={"instance": instance} if instance is not None else None,
    )


def _unavailable(origin: InstanceOrigin) -> PackageError:
    return PackageError(
        409,
        "instance_unavailable",
        f"{origin_authority(origin)} isn't reachable right now.",
        details={"instance": origin_authority(origin)},
    )


class InstanceCatalogs:
    """Copies of what trusted instances offer, and their archives and pictures."""

    def __init__(self, session_factory: Any, federation: FederationService | None) -> None:
        """Asks nobody without ``federation`` or while it is not active."""
        self._factory = session_factory
        self._federation = federation
        # The copies that this controller parsed, with their digests.
        self._parsed: dict[InstanceOrigin, tuple[str, list[RemotePackage]]] = {}
        self._asking: dict[InstanceOrigin, asyncio.Task[None]] = {}
        # One archive of each instance at a time, so a slow one holds up only itself.
        self._archives: defaultdict[InstanceOrigin, asyncio.Lock] = defaultdict(asyncio.Lock)
        # None for an archive that this Cognis refuses: the same bytes break the same rules.
        self._inspected: OrderedDict[tuple[str, str, str], InspectedRelease | None] = OrderedDict()
        self._pictures: OrderedDict[str, bytes] = OrderedDict()

    # --- Whom to ask ---

    async def _trusted(self) -> list[InstanceOrigin]:
        """The instances whose offers count now."""
        runtime = self._federation.runtime if self._federation is not None else None
        if self._federation is None or runtime is None:
            return []
        state = await self._federation.policy.read()
        return sorted(
            origin
            for origin in state.trusted
            if origin != runtime.local.origin and state.trusts(origin)
        )

    async def _get(
        self, origin: InstanceOrigin, target: str, *, limit: int, timeout: float
    ) -> FederationResponse:
        """Ask one instance for something, as this instance.

        Trust is checked before every request, since it can end at any time.
        """
        runtime = self._federation.runtime if self._federation is not None else None
        if runtime is None or origin not in await self._trusted():
            raise FederationUnreachableError
        return await runtime.client.request(
            origin,
            "GET",
            target,
            subject=INSTANCE_SUBJECT,
            max_response_bytes=limit,
            timeout=timeout,
        )

    # --- Copies ---

    async def catalogs(self) -> list[InstanceCatalog]:
        """What every trusted instance offers, from the copies. Waits for no instance.

        Copies that are not fresh are asked for again in the background.
        """
        origins = await self._trusted()
        if not origins:
            return []
        row = FederationPackageCatalogRow
        # Whoever reads a state from before an answer has to learn that one was due.
        asked = set(self._asking)
        async with self._factory() as db:
            known = {
                found.origin: found
                for found in await db.execute(
                    select(row.origin, row.digest, row.read_at, row.failed_at).where(
                        row.origin.in_(origins)
                    )
                )
            }
        now = utc_now()
        asked |= self._asking.keys()
        found: list[InstanceCatalog] = []
        for origin in origins:
            copy = known.get(origin)
            read_at = as_utc(copy.read_at) if copy is not None and copy.read_at else None
            failed_at = as_utc(copy.failed_at) if copy is not None and copy.failed_at else None
            due = (
                failed_at + RETRY_AFTER
                if failed_at is not None
                else read_at + ASK_AGAIN_AFTER
                if read_at is not None
                else now
            )
            if due <= now:
                self.ask(origin)
                asked.add(origin)
            packages: list[RemotePackage] = []
            if copy is not None and read_at is not None and read_at > now - COPY_LIFETIME:
                packages = await self._packages(origin, copy.digest)
            answering = failed_at is None
            if not answering:
                packages = [_silent(package) for package in packages]
            found.append(
                InstanceCatalog(
                    origin,
                    "unreachable" if not answering else "ok" if read_at is not None else "loading",
                    packages,
                    origin in asked,
                )
            )
        return found

    async def package(self, package_id: str) -> RemotePackage | None:
        """One offered package by its ID here, from the copies."""
        return next(
            (
                package
                for catalog in await self.catalogs()
                for package in catalog.packages
                if package.entry.id == package_id
            ),
            None,
        )

    async def _packages(self, origin: InstanceOrigin, digest: str | None) -> list[RemotePackage]:
        parsed = self._parsed.get(origin)
        if parsed is None or parsed[0] != digest:
            async with self._factory() as db:
                copy = await db.get(FederationPackageCatalogRow, origin)
            if copy is None or copy.packages is None or copy.digest is None:
                return []
            packages = await foreign_work(
                INSTANCE_SUBJECT, origin, _packages_here, origin, copy.packages
            )
            parsed = self._parsed[origin] = (copy.digest, packages)
        return parsed[1]

    async def refresh(self) -> None:
        """Ask every trusted instance again, and drop the copies that do not count any more.

        Run it every hour with a lease.
        """
        origins = await self._trusted()
        row = FederationPackageCatalogRow
        async with self._factory() as db:
            await db.execute(delete(row).where(row.origin.not_in(origins)))
            await db.execute(
                update(row)
                .where(row.read_at <= utc_now() - COPY_LIFETIME)
                .values(packages=None, digest=None, read_at=None)
            )
            await db.commit()
        for origin in self._parsed.keys() - set(origins):
            del self._parsed[origin]
        places = asyncio.Semaphore(_CONCURRENT_READS)

        async def ask(origin: InstanceOrigin) -> None:
            async with places:
                await asyncio.shield(self.ask(origin))

        async with asyncio.TaskGroup() as reads:
            for origin in origins:
                reads.create_task(ask(origin))

    def ask(self, origin: InstanceOrigin) -> asyncio.Task[None]:
        """Read the listing of one instance again, once for all who want it now.

        Shield it when you await it for one caller.
        """
        running = self._asking.get(origin)
        if running is None:
            running = self._asking[origin] = asyncio.create_task(
                self._read(origin), name="federation-package-listing"
            )
            running.add_done_callback(lambda done: self._asked(origin, done))
        return running

    def _asked(self, origin: InstanceOrigin, done: asyncio.Task[None]) -> None:
        self._asking.pop(origin, None)
        if not done.cancelled() and (error := done.exception()) is not None:
            logger.error(
                "package listing of another instance could not be kept instance=%s error=%s",
                origin,
                type(error).__name__,
            )

    async def _read(self, origin: InstanceOrigin) -> None:
        asked_at = utc_now()
        try:
            answer = await self._get(
                origin, PACKAGES_PATH, limit=MAX_OFFER_BYTES, timeout=_LISTING_TIMEOUT_SECONDS
            )
            # 404: its Cognis is older, or it does not federate with this one. No offer.
            if answer.status in (401, 404):
                packages = []
            elif answer.status == 200:
                packages = await foreign_work(
                    INSTANCE_SUBJECT, origin, _read_listing, answer.body, origin
                )
            else:
                raise FederationUnreachableError
        except (FederationUnreachableError, ValueError):
            LISTING_READS.labels(outcome="failed").inc()
            await self._keep(origin, asked_at, {"failed_at": asked_at})
            return
        LISTING_READS.labels(outcome="ok").inc()
        digest = hashlib.sha256(json.dumps(packages).encode()).hexdigest()
        await self._keep(
            origin,
            asked_at,
            {"packages": packages, "digest": digest, "read_at": asked_at, "failed_at": None},
        )

    async def _keep(
        self, origin: InstanceOrigin, asked_at: datetime, values: dict[str, Any]
    ) -> None:
        """Store what was learned, unless a later question had its outcome already."""
        row = FederationPackageCatalogRow
        async with self._factory() as db:
            assert self._federation is not None
            if not (await self._federation.policy.read_in(db)).trusts(origin):
                return
            await db.execute(
                dialect_insert(db, row)
                .values(origin=origin, **values)
                .on_conflict_do_update(
                    index_elements=[row.origin],
                    set_=values,
                    where=and_(
                        or_(row.read_at.is_(None), row.read_at <= asked_at),
                        or_(row.failed_at.is_(None), row.failed_at <= asked_at),
                    ),
                )
            )
            await db.commit()

    # --- What is installed ---

    async def offer(self, package_id: str, version: str) -> RemoteOffer:
        """A version that the instance offers now, by asking it again.

        409 ``instance_unavailable`` when it does not answer, ``not_offered`` when it does
        not offer the version (any more) or is not trusted (any more), and
        ``requires_newer_cognis`` when this Cognis is too old for it.
        """
        known = await self.package(package_id)
        if known is None:
            raise _not_offered()
        await asyncio.shield(self.ask(known.origin))
        package = await self.package(package_id)
        if package is None:
            raise _not_offered(known.origin)
        if not package.answering:
            raise _unavailable(package.origin)
        entry = package.entry.version(version)
        if entry is None or entry.archive is None:
            raise _not_offered(known.origin)
        if entry.install_blocked is not None:
            raise requires_newer_cognis(entry.requires_cognis)
        return RemoteOffer(package, entry, entry.archive)

    async def fetch(self, offer: RemoteOffer) -> AdaptedRelease:
        """The archive of an offer, checked against the listing and adapted to its ID here."""
        async with self._archives[offer.package.origin]:
            release = await self._fetch(offer.package, offer.version)
        if release.install_blocked is not None:
            raise requires_newer_cognis(release.requires_cognis)
        return release

    async def _fetch(self, package: RemotePackage, version: IndexVersion) -> AdaptedRelease:
        assert version.archive is not None  # ``IndexPackage`` asks for one.
        offer = RemoteOffer(package, version, version.archive)
        data = await self._file(
            package,
            ARCHIVE_TARGET.format(package_id=package.remote_id, version=version.version),
            version.archive,
            _ARCHIVE_TIMEOUT_SECONDS,
        )
        if data is None:
            raise offer.mismatch()
        release = await foreign_work(
            INSTANCE_SUBJECT,
            package.origin,
            adapt_release,
            data,
            remote_id=package.remote_id,
            local_id=package.entry.id,
            version=version.version,
        )
        # People chose by what the listing said.
        kind = "app" if release.manifest.get("app") is not None else "skill"
        if (release.manifest["name"], kind) != (version.name, package.entry.kind):
            raise offer.mismatch()
        return release

    async def _file(
        self, package: RemotePackage, target: str, listed: Any, timeout: float
    ) -> bytes | None:
        """A listed file, or None when what came is not what the listing says."""
        try:
            answer = await self._get(package.origin, target, limit=listed.size, timeout=timeout)
        except FederationUnreachableError as exc:
            self.ask(package.origin)
            raise _unavailable(package.origin) from exc
        if answer.status != 200:
            # The copy that led here may be out of date.
            self.ask(package.origin)
            if answer.status in (401, 404):
                raise _not_offered(package.origin)
            raise _unavailable(package.origin)
        digest = await asyncio.to_thread(lambda: hashlib.sha256(answer.body).hexdigest())
        if len(answer.body) != listed.size or digest != listed.sha256:
            logger.warning(
                "file of another instance refused instance=%s package_id=%s reason=digest",
                package.origin,
                package.entry.id,
            )
            return None
        return answer.body

    # --- What is shown before ---

    async def inspect(self, package: RemotePackage, version: IndexVersion) -> InspectedRelease:
        """What an offered version can do, read from its archive. Nothing is stored.

        Raises what :meth:`fetch` raises, except that a release for a newer Cognis is
        described too.
        """
        assert version.archive is not None
        key = (package.entry.id, version.version, version.archive.sha256)
        async with self._archives[package.origin]:
            if key in self._inspected:
                known = self._inspected[key]
                if known is None:
                    raise unusable()
                return known
            try:
                release = await self._fetch(package, version)
            except PackageError as exc:
                if exc.code == "validation_failed":
                    self._remember(key, None)
                raise
            found = InspectedRelease(
                release_digest=await asyncio.to_thread(
                    lambda: hashlib.sha256(release.data).hexdigest()
                ),
                size_bytes=len(release.data),
                capabilities=[item.model_dump(mode="json") for item in release.capabilities],
                executable=release.executable,
                install_blocked=release.install_blocked,
                requires_cognis=release.requires_cognis,
            )
            if len(json.dumps(found.capabilities)) <= _INSPECTION_BYTES:
                self._remember(key, found)
            return found

    def _remember(self, key: tuple[str, str, str], found: InspectedRelease | None) -> None:
        self._inspected[key] = found
        while len(self._inspected) > _INSPECTED_RELEASES:
            self._inspected.popitem(last=False)

    async def media(
        self,
        package: RemotePackage,
        version: IndexVersion,
        name: str,
        kinds: tuple[MediaKind, ...],
    ) -> bytes:
        """A listed picture within the tightest limit of its kinds, its digest checked."""
        listed = version.media[name]
        content = self._pictures.get(listed.sha256)
        if listed.size > min(store_media_limit(name, kind) for kind in kinds) or (
            content is not None and len(content) != listed.size
        ):
            raise PackageError(404, "media_not_found", "Store media not found.")
        if content is None:
            content = await self._file(
                package,
                MEDIA_TARGET.format(
                    package_id=package.remote_id, version=version.version, name=name
                ),
                listed,
                _LISTING_TIMEOUT_SECONDS,
            )
            if content is None:
                raise PackageError(404, "media_not_found", "Store media not found.")
        self._pictures[listed.sha256] = content
        self._pictures.move_to_end(listed.sha256)
        kept = sum(map(len, self._pictures.values()))
        while kept > _PICTURE_BYTES:
            kept -= len(self._pictures.popitem(last=False)[1])
        return content

    async def aclose(self) -> None:
        """Stop asking. Call it before federation closes its connections."""
        running = list(self._asking.values())
        for task in running:
            task.cancel()
        for task in running:
            with suppress(asyncio.CancelledError):
                await task


def _silent(package: RemotePackage) -> RemotePackage:
    return RemotePackage(
        package.origin,
        package.remote_id,
        package.publisher_name,
        package.publisher_handle,
        package.entry,
        answering=False,
    )


# --- Reading a listing ---


def _read_listing(body: bytes, origin: InstanceOrigin) -> list[dict[str, Any]]:
    """Clean a listing (blocking). Raises ``ValueError`` for what is not one.

    A package that breaks a rule is left out, and the others stay.
    """
    packages: dict[str, dict[str, Any]] = {}
    listing = load_json_object(body, max_values=MAX_CONTENT_VALUES)
    for raw in PackageListing.model_validate(listing).packages:
        try:
            package = _cleaned(raw, origin)
        except ValueError:
            logger.warning("offered package refused instance=%s reason=invalid", origin)
            continue
        packages.setdefault(package["id"], package)
    return list(packages.values())


def _cleaned(raw: dict[str, Any], origin: InstanceOrigin) -> dict[str, Any]:
    versions = raw.get("versions")
    if not isinstance(versions, list) or not all(isinstance(item, dict) for item in versions):
        raise ValueError("A package has versions")
    unclaimed = [
        # What it says that it can do is not even read.
        {key: value for key, value in item.items() if key not in {"capabilities", "executable"}}
        for item in versions
    ]
    offered = OfferedPackage.model_validate({**raw, "versions": unclaimed, "bundled": False})
    if (
        OFFERED_ID.fullmatch(offered.id) is None
        or len(offered.id) > MAX_ID_LENGTH
        or offered.publisher != offered.id.rpartition(".")[0]
    ):
        raise ValueError("This is no package that a person can publish")
    handle = parse_handle(offered.offered_by.handle)
    if handle_origin(handle) != origin:
        raise ValueError("The publisher belongs to another instance")
    package = {
        "id": offered.id,
        "publisher": offered.publisher,
        "kind": offered.kind,
        "offered_by": {
            "handle": str(handle),
            "name": clean_line(offered.offered_by.name, MAX_NAME_LENGTH) or handle.username,
        },
        "versions": [
            _cleaned_version(item)
            for item in offered.versions[:MAX_OFFERED_VERSIONS]
            if item.archive is not None and item.archive.size <= MAX_PACKAGE_BYTES
        ],
    }
    # Refuses now what could not be read later, such as a package without a usable version.
    _package_here(origin, package)
    return package


def _cleaned_version(version: IndexVersion) -> dict[str, Any]:
    clean = version.model_dump(mode="json", exclude={"capabilities", "executable"})
    clean["name"] = clean_line(version.name, MAX_NAME_LENGTH) or "App"
    clean["summary"] = clean_line(version.summary, 500)
    clean["license"] = clean_line(version.license, 80)
    clean["description_md"] = version.description_md[:MAX_DESCRIPTION_LENGTH]
    clean["notes_md"] = version.notes_md[:MAX_NOTES_LENGTH]
    store = clean["store"]
    store["tagline"] = clean_line(store["tagline"], 80)
    store["keywords"] = _lines(store["keywords"], 40)
    for shot in store["screenshots"]:
        shot["caption"] = clean_line(shot["caption"], 80)
    for url in ("homepage", "support", "source"):
        if store[url] is not None and len(store[url]) > 2_000:
            store[url] = None
    clean["i18n"] = {
        tag: {
            "name": clean_line(text.name or "", 80) or None,
            "tagline": clean_line(text.tagline or "", 80) or None,
            "description_md": text.description_md[:MAX_DESCRIPTION_LENGTH]
            if text.description_md is not None
            else None,
            "captions": [clean_line(item or "", 80) or None for item in text.captions],
        }
        for tag, text in list(version.i18n.items())[:MAX_LANGUAGES]
    }
    return clean


def _lines(values: Iterable[str], limit: int) -> list[str]:
    return [line for value in values if (line := clean_line(value, limit))]


def _packages_here(origin: InstanceOrigin, kept: list[dict[str, Any]]) -> list[RemotePackage]:
    """A kept listing. A controller of another version may have kept a package that this one
    does not understand; it is left out, and never costs anybody the Store."""
    packages = []
    for package in kept:
        try:
            packages.append(_package_here(origin, package))
        except (ValueError, LookupError, TypeError):
            logger.warning("kept package cannot be read instance=%s reason=invalid", origin)
    return packages


def _package_here(origin: InstanceOrigin, kept: dict[str, Any]) -> RemotePackage:
    """A kept package with its ID here. Raises ``ValueError`` when it cannot be shown."""
    for version in kept["versions"]:
        # Python refuses to read a number of thousands of digits, and a column to keep it.
        for number in (version["version"], version.get("requires_cognis")):
            if number is not None and len(number) > MAX_VERSION_LENGTH:
                raise ValueError("A version number is too long")
    return RemotePackage(
        origin=origin,
        remote_id=kept["id"],
        publisher_name=kept["offered_by"]["name"],
        publisher_handle=kept["offered_by"]["handle"],
        entry=IndexPackage.model_validate(
            {
                "id": federated_package_id(origin, kept["id"]),
                "publisher": FEDERATED_PUBLISHER,
                "kind": kept["kind"],
                "versions": kept["versions"],
            }
        ),
    )
