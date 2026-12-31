"""The instance client of the official Cognis Store (C1, C3).

:class:`StoreTransport` owns every request to the store: one ``httpx`` client
without proxies from the environment and without redirects, with hard byte caps
on streamed bodies. It reads ``packages.official_store.enabled`` on every call
and raises before any I/O when the store is off. Nothing else in Cognis talks to
the store, and reads of releases already fetched never use it.

:class:`OfficialStoreClient` fetches the signed index, verifies the signature
before parsing, enforces the rollback rule against the generation persisted in
``internal.official_store_index`` (shared by every replica, kept across
restarts), and caches the verified index per replica for one hour. Archive and
media paths are built only from validated IDs and checked against the digests
of the verified index.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Literal

import httpx
import sqlalchemy as sa
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from packaging.version import Version
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

from cognis import __version__ as COGNIS_VERSION
from cognis import json_codec as json
from cognis.api.package_models import StoreCapability
from cognis.core.packages import store_keys
from cognis.core.packages.files import MAX_PACKAGE_BYTES
from cognis.core.packages.locales import LANGUAGE_TAG, match_language
from cognis.core.packages.manifest import (
    PUBLISHER_AVATAR_LIMIT,
    StoreCategoryId,
    store_media_limit,
)
from cognis.core.packages.planner import PackageError
from cognis.settings_schema import (
    OFFICIAL_STORE_ENABLED_KEY,
    OFFICIAL_STORE_URL_KEY,
    get_setting_spec,
    validate_https_origin,
)
from cognis.store.models import Setting

logger = logging.getLogger(__name__)

INDEX_STATE_KEY = "internal.official_store_index"
INDEX_LIMIT = 5 * 1024**2
SIGNATURE_LIMIT = 16 * 1024
INDEX_TTL_SECONDS = 3600.0
REQUEST_TIMEOUT_SECONDS = 10.0
# Package publishers the store may never use: bundled packages, instance publishers and
# packages of other instances (``federated_release``).
RESERVED_PUBLISHERS = re.compile(r"cognis|(?:local|fed)(\..*)?")

_SEMVER = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
_PACKAGE_ID = r"[a-z0-9-]+(?:\.[a-z0-9-]+)+"
_MEDIA_NAME = r"[A-Za-z0-9._-]{1,64}"


def _media_name_ok(name: str) -> bool:
    """A C1 media name, never one that a path would read as a directory."""
    return re.fullmatch(_MEDIA_NAME, name) is not None and name not in {".", ".."}


_CORRELATION_HEADERS = ("cf-ray", "x-request-id")

StoreStatus = Literal["ok", "disabled", "unreachable"]
MediaKind = Literal["icon", "banner", "screenshot"]


class StoreUnavailable(Exception):  # noqa: N818 - a state, not a programming error
    """The store is off, or nothing verified could be read from it.

    ``status`` is what the catalog shows; ``reason`` is a content-free code for logs
    and tests (``bad_signature``, ``rollback``, ``redirect`` …).
    """

    def __init__(self, status: Literal["disabled", "unreachable"], reason: str) -> None:
        super().__init__(f"{status}: {reason}")
        self.status = status
        self.reason = reason


# -- index models (C1) -------------------------------------------------------------------


class _IndexModel(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class IndexGithub(_IndexModel):
    """The GitHub account a publisher links; the profile URL is derived from the login."""

    login: str = Field(pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")

    @property
    def url(self) -> str:
        return f"https://github.com/{self.login}"


class IndexPublisher(_IndexModel):
    """A publisher of store packages."""

    name: str
    verified: bool = False
    url: str | None = None
    github: IndexGithub | None = None
    bio: str | None = Field(default=None, max_length=500)
    avatar: IndexMedia | None = None


class IndexFeatured(_IndexModel):
    """The store's curated items.

    ``heroes`` is the rotating hero in order; ``hero`` is its first item, kept for
    Cognis versions that read only one. An index without ``heroes`` has ``hero`` alone.
    """

    hero: str | None = None
    heroes: list[str] = Field(default_factory=list)

    @property
    def hero_ids(self) -> list[str]:
        """The hero package IDs in order, from either index shape."""
        if self.heroes:
            return list(self.heroes)
        return [self.hero] if self.hero is not None else []


class IndexArchive(_IndexModel):
    """Digest and exact size of a release archive."""

    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(gt=0)


class IndexMedia(_IndexModel):
    """Digest and exact size of one media file."""

    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(gt=0)
    mime: str | None = None


class IndexScreenshot(_IndexModel):
    """A screenshot by media name, with its caption."""

    src: str = Field(pattern=rf"^{_MEDIA_NAME}$")
    caption: str = Field(max_length=80)


class IndexStoreBlock(_IndexModel):
    """The manifest store block of a version, with media names instead of paths."""

    tagline: str = Field(max_length=80)
    category: StoreCategoryId
    keywords: list[str] = Field(default_factory=list, max_length=8)
    icon: str = Field(pattern=rf"^{_MEDIA_NAME}$")
    banner: str | None = Field(default=None, pattern=rf"^{_MEDIA_NAME}$")
    screenshots: list[IndexScreenshot] = Field(default_factory=list, max_length=8)
    homepage: str | None = None
    support: str | None = None
    source: str | None = None

    def media_kinds(self, name: str) -> tuple[MediaKind, ...]:
        """Every role a media name has in this listing; one file may have several."""
        kinds: list[MediaKind] = []
        if name == self.icon:
            kinds.append("icon")
        if name == self.banner:
            kinds.append("banner")
        if any(item.src == name for item in self.screenshots):
            kinds.append("screenshot")
        return tuple(kinds)


class IndexI18n(_IndexModel):
    """A version's listing in one language; what it leaves out shows in the default.

    ``captions`` follow the order of the screenshots; null keeps that caption.
    """

    name: str | None = Field(default=None, min_length=1, max_length=80)
    tagline: str | None = Field(default=None, min_length=1, max_length=80)
    summary: str | None = None
    description_md: str | None = None
    captions: list[str | None] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def _caption_length(self) -> IndexI18n:
        if any(caption is not None and len(caption) > 80 for caption in self.captions):
            raise ValueError("a caption has at most 80 characters")
        return self


class IndexVersion(_IndexModel):
    """One offered version of a store package."""

    version: str = Field(pattern=rf"^{_SEMVER}$")
    released_at: date | None = None
    requires_cognis: str | None = Field(default=None, pattern=rf"^{_SEMVER}$")
    archive: IndexArchive | None = None
    name: str
    summary: str = ""
    store: IndexStoreBlock
    media: dict[str, IndexMedia] = Field(default_factory=dict)
    description_md: str = ""
    notes_md: str = ""
    license: str = ""
    executable: bool = False
    capabilities: list[StoreCapability] = Field(default_factory=list)
    # The listing in each language the package has, by language tag (Phase E2).
    i18n: dict[str, IndexI18n] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _languages(self) -> IndexVersion:
        for tag, listing in self.i18n.items():
            if not LANGUAGE_TAG.fullmatch(tag):
                raise ValueError(f"invalid language tag {tag!r}")
            if len(listing.captions) > len(self.store.screenshots):
                raise ValueError(f"{tag}: more captions than screenshots")
        return self

    def listing_in(self, wanted: str | None) -> IndexI18n | None:
        """The listing in ``wanted`` (or its base language), if the version has it."""
        tag = match_language(list(self.i18n), wanted)
        return self.i18n[tag] if tag is not None else None

    @model_validator(mode="after")
    def _media_listed(self) -> IndexVersion:
        for name in self.media:
            if not _media_name_ok(name):
                raise ValueError(f"invalid media name {name!r}")
        names = [self.store.icon, *(item.src for item in self.store.screenshots)]
        if self.store.banner is not None:
            names.append(self.store.banner)
        missing = [name for name in names if name not in self.media]
        if missing:
            raise ValueError(f"media not listed: {', '.join(missing)}")
        return self

    @property
    def install_blocked(self) -> Literal["requires_cognis"] | None:
        """Why this Cognis cannot install the version, if it cannot."""
        if self.requires_cognis is not None and Version(self.requires_cognis) > Version(
            COGNIS_VERSION
        ):
            return "requires_cognis"
        return None


class IndexPackage(_IndexModel):
    """A package of the store index; ``versions`` is the current offer, newest first."""

    id: str = Field(pattern=rf"^{_PACKAGE_ID}$")
    publisher: str = Field(pattern=r"^[a-z0-9-]+(?:\.[a-z0-9-]+)*$")
    bundled: bool = False
    kind: Literal["app", "skill"]
    versions: list[IndexVersion] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> IndexPackage:
        numbers = [version_tuple(item.version) for item in self.versions]
        if len(set(numbers)) != len(numbers):
            raise ValueError(f"{self.id}: duplicate versions")
        if not self.bundled and any(item.archive is None for item in self.versions):
            raise ValueError(f"{self.id}: every version needs an archive")
        # Newest first, whatever order the file used.
        object.__setattr__(
            self,
            "versions",
            sorted(self.versions, key=lambda item: version_tuple(item.version), reverse=True),
        )
        return self

    @property
    def store_package(self) -> bool:
        """Whether this instance may fetch the package at all (not bundled, publisher not reserved)."""
        return (
            not self.bundled
            and RESERVED_PUBLISHERS.fullmatch(self.publisher) is None
            and self.id.startswith(f"{self.publisher}.")
            and "." not in self.id.removeprefix(f"{self.publisher}.")
        )

    def version(self, version: str) -> IndexVersion | None:
        """The offered version, if it is in the offer."""
        return next((item for item in self.versions if item.version == version), None)

    @property
    def shown(self) -> IndexVersion:
        """The newest installable version, else the newest."""
        return next(
            (item for item in self.versions if item.install_blocked is None), self.versions[0]
        )


class StoreIndex(_IndexModel):
    """The verified store index (C1, ``format`` 1)."""

    format: Literal[1]
    generated_at: AwareDatetime
    publishers: dict[str, IndexPublisher] = Field(default_factory=dict)
    featured: IndexFeatured | None = None
    packages: list[IndexPackage] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique(self) -> StoreIndex:
        ids = [item.id for item in self.packages]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate package ids")
        return self

    def package(self, package_id: str) -> IndexPackage | None:
        """The index entry of a package."""
        return next((item for item in self.packages if item.id == package_id), None)


def version_tuple(version: str) -> tuple[int, ...]:
    """A SemVer ``major.minor.patch`` as a sortable key."""
    return tuple(int(part) for part in version.split("."))


def check_package_id(package_id: str) -> None:
    """Refuse an ID that could not name a store package (before any path is built)."""
    if re.fullmatch(_PACKAGE_ID, package_id) is None:
        raise PackageError(404, "package_not_found", "This app is not available.")


def check_version(version: str) -> None:
    """Refuse anything that is not a plain SemVer (before any path is built)."""
    if re.fullmatch(_SEMVER, version) is None:
        raise PackageError(404, "package_not_found", "This app is not available.")


def check_publisher_id(publisher_id: str) -> None:
    """Refuse a publisher ID that could not be listed in the index."""
    if re.fullmatch(r"[a-z0-9-]+", publisher_id) is None:
        raise PackageError(404, "media_not_found", "Store media not found.")


def check_media_name(name: str) -> None:
    """Refuse a media name that could not be listed in the index."""
    if not _media_name_ok(name):
        raise PackageError(404, "media_not_found", "Store media not found.")


def requires_newer_cognis(needed: str | None) -> PackageError:
    """The refusal of a version that this Cognis is too old for."""
    return PackageError(
        409,
        "requires_newer_cognis",
        f"This version needs Cognis {needed} or later.",
        details={"requires_cognis": needed},
    )


# -- transport ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StoreSettings:
    """The admin's store configuration, read fresh for each call."""

    enabled: bool
    url: str


@dataclass(frozen=True)
class StoreFetch:
    """A response body read within its cap; ``status`` is 200 or 304."""

    status: int
    body: bytes
    etag: str | None


class StoreTransport:
    """The single gate for every request to the store.

    One ``httpx.AsyncClient`` (``trust_env=False``, no redirects, 10 s timeout).
    ``enabled`` is checked on every call before any I/O. Tests pass an
    ``httpx.MockTransport`` as ``transport``.
    """

    def __init__(
        self, session_factory: Any, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._factory = session_factory
        self._client = httpx.AsyncClient(
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )

    async def settings(self) -> StoreSettings:
        """Read whether the store is on and its address (database only, never the store)."""
        from cognis.store.queries import get_setting_value

        async with self._factory() as db:
            enabled = await get_setting_value(
                db, OFFICIAL_STORE_ENABLED_KEY, get_setting_spec(OFFICIAL_STORE_ENABLED_KEY).default
            )
            url = await get_setting_value(
                db, OFFICIAL_STORE_URL_KEY, get_setting_spec(OFFICIAL_STORE_URL_KEY).default
            )
        return StoreSettings(enabled is True, str(url))

    async def get(
        self, path: str, *, limit: int, etag: str | None = None, operation: str
    ) -> StoreFetch:
        """GET one store path; the body is read only up to ``limit`` bytes.

        Raises :class:`StoreUnavailable` when the store is off (before any I/O), for
        any status other than 200 (or 304 when ``etag`` was sent), any redirect, a
        body over the cap and any transport failure.
        """
        settings = await self.settings()
        if not settings.enabled:
            raise StoreUnavailable("disabled", "disabled")
        try:
            validate_https_origin(OFFICIAL_STORE_URL_KEY, settings.url)
        except ValueError:
            raise StoreUnavailable("unreachable", "invalid_url") from None
        url = settings.url.rstrip("/") + path
        host = httpx.URL(url).host
        # Identity only: the cap counts the bytes on the wire, and nothing inflates them.
        headers = {"Accept-Encoding": "identity"}
        if etag is not None:
            headers["If-None-Match"] = etag
        try:
            async with self._client.stream("GET", url, headers=headers) as response:
                correlation = next(
                    (
                        response.headers[name]
                        for name in _CORRELATION_HEADERS
                        if name in response.headers
                    ),
                    None,
                )

                def refuse(reason: str) -> StoreUnavailable:
                    logger.warning(
                        "official store request refused operation=%s host=%s status=%s "
                        "reason=%s correlation_id=%s",
                        operation,
                        host,
                        response.status_code,
                        reason,
                        correlation,
                    )
                    return StoreUnavailable("unreachable", reason)

                # httpx counts 304 among redirects; it is the conditional answer here.
                if response.status_code == 304 and etag is not None:
                    return StoreFetch(304, b"", etag)
                if response.is_redirect:
                    raise refuse("redirect")
                if response.status_code != 200:
                    raise refuse("status")
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise refuse("encoding")
                declared = response.headers.get("content-length")
                if declared is not None and declared.isdigit() and int(declared) > limit:
                    raise refuse("too_large")
                body = bytearray()
                async for chunk in response.aiter_raw():
                    body.extend(chunk)
                    if len(body) > limit:
                        raise refuse("too_large")
                return StoreFetch(200, bytes(body), response.headers.get("etag"))
        except httpx.HTTPError as exc:
            logger.warning(
                "official store request failed operation=%s host=%s category=%s",
                operation,
                host,
                type(exc).__name__,
            )
            raise StoreUnavailable("unreachable", "transport") from exc

    async def aclose(self) -> None:
        """Close the HTTP client."""
        await self._client.aclose()


# -- client ------------------------------------------------------------------------------


@dataclass(frozen=True)
class _CachedIndex:
    url: str
    body: bytes
    signature: bytes
    etag: str | None
    index: StoreIndex
    fetched_at: float


@dataclass(frozen=True)
class StoreOffer:
    """A version in the current verified offer that this instance can install."""

    package: IndexPackage
    version: IndexVersion
    archive: IndexArchive


def _verify_signature(body: bytes, signature_file: bytes) -> None:
    try:
        document = json.loads(signature_file)
    except ValueError:
        raise StoreUnavailable("unreachable", "bad_signature_file") from None
    if not isinstance(document, dict) or document.get("format") != 1:
        raise StoreUnavailable("unreachable", "bad_signature_file")
    signatures = document.get("signatures")
    if not isinstance(signatures, list):
        raise StoreUnavailable("unreachable", "bad_signature_file")
    for item in signatures:
        if not isinstance(item, dict):
            continue
        key = store_keys.OFFICIAL_STORE_KEYS.get(str(item.get("key_id")))
        signature = item.get("sig")
        if key is None or not isinstance(signature, str):
            continue
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(key, validate=True)).verify(
                base64.b64decode(signature, validate=True), body
            )
        except (InvalidSignature, ValueError, binascii.Error):
            continue
        return
    raise StoreUnavailable("unreachable", "bad_signature")


def _generation(body: bytes) -> datetime:
    """The ``generated_at`` of a verified index, before the full parse."""
    try:
        document = json.loads(body)
        generated_at = datetime.fromisoformat(document["generated_at"])
    except (ValueError, TypeError, KeyError):
        raise StoreUnavailable("unreachable", "invalid_index") from None
    if generated_at.tzinfo is None:
        raise StoreUnavailable("unreachable", "invalid_index")
    return generated_at.astimezone(UTC)


class OfficialStoreClient:
    """Read the verified store index and fetch archives and media through one transport."""

    def __init__(self, session_factory: Any, transport: StoreTransport) -> None:
        self._factory = session_factory
        self.transport = transport
        self._cache: _CachedIndex | None = None
        self._lock = asyncio.Lock()

    async def index(self) -> StoreIndex:
        """The verified index: cached for an hour per replica, refetched with its ETag after.

        Raises :class:`StoreUnavailable`. A disabled store raises before any I/O, also
        with a warm cache.
        """
        settings = await self.transport.settings()
        if not settings.enabled:
            raise StoreUnavailable("disabled", "disabled")
        cached = self._fresh(settings.url, await self._floor())
        if cached is not None:
            return cached.index
        async with self._lock:
            # Another request may have refreshed the cache while this one waited, and
            # another replica may have moved the floor since it was read above.
            cached = self._fresh(settings.url, await self._floor())
            if cached is not None:
                return cached.index
            return await self._fetch(settings.url)

    async def _floor(self) -> str | None:
        """The digest of the generation some replica accepted last (database only)."""
        async with self._factory() as db:
            row = await db.get(Setting, INDEX_STATE_KEY)
        stored = row.value if row is not None and isinstance(row.value, dict) else {}
        digest = stored.get("sha256")
        return digest if isinstance(digest, str) else None

    def _fresh(self, url: str, floor: str | None) -> _CachedIndex | None:
        """The cached index while it is young and still the newest any replica accepted.

        Another replica that accepted a newer generation moves the floor, so this
        replica refetches instead of serving an older offer for the rest of the hour.
        """
        cached = self._cache
        if (
            cached is not None
            and cached.url == url
            and time.monotonic() - cached.fetched_at < INDEX_TTL_SECONDS
            and floor == hashlib.sha256(cached.body).hexdigest()
        ):
            return cached
        return None

    async def _fetch(self, url: str) -> StoreIndex:
        previous = self._cache if self._cache is not None and self._cache.url == url else None
        # A failed refresh forgets the cached body, so the next one asks without its ETag.
        self._cache = None
        fetched = await self.transport.get(
            "/v1/index.json",
            limit=INDEX_LIMIT,
            etag=previous.etag if previous is not None else None,
            operation="index",
        )
        if fetched.status == 304:
            # Only sent with the ETag of a cached, verified body.
            assert previous is not None
            body, signature, etag = previous.body, previous.signature, previous.etag
        else:
            body, etag = fetched.body, fetched.etag
            signature = (
                await self.transport.get(
                    "/v1/index.json.sig", limit=SIGNATURE_LIMIT, operation="index_signature"
                )
            ).body
        try:
            _verify_signature(body, signature)
            index = await self._accept_generation(body)
        except StoreUnavailable as exc:
            logger.warning(
                "official store index refused host=%s reason=%s", httpx.URL(url).host, exc.reason
            )
            raise
        self._cache = _CachedIndex(url, body, signature, etag, index, time.monotonic())
        return index

    async def _accept_generation(self, body: bytes) -> StoreIndex:
        """Apply the rollback rule against the generation every replica persisted (C1).

        Runs on signed bytes. A lower generation, or other bytes with the same
        generation, are refused; then the index is parsed, and only an index that
        parses becomes the new floor. The settings row is locked for the check.
        """
        from cognis.store.queries import insert_row_if_absent

        generated_at = _generation(body)
        digest = hashlib.sha256(body).hexdigest()

        def parse() -> StoreIndex:
            try:
                return StoreIndex.model_validate_json(body)
            except ValidationError:
                raise StoreUnavailable("unreachable", "invalid_index") from None

        state = {"generated_at": generated_at.isoformat(), "sha256": digest}
        async with self._factory() as db:
            inserted = await insert_row_if_absent(
                db,
                Setting.__table__,  # type: ignore[arg-type]
                {
                    "key": INDEX_STATE_KEY,
                    "value": state,
                    "category": "internal",
                    "updated_at": datetime.now(UTC),
                },
                index_elements=["key"],
            )
            if inserted:
                index = parse()  # a refusal leaves the insert uncommitted
                await db.commit()
                return index
            row = await db.scalar(
                sa.select(Setting).where(Setting.key == INDEX_STATE_KEY).with_for_update()
            )
            assert row is not None
            stored = row.value if isinstance(row.value, dict) else {}
            try:
                floor = datetime.fromisoformat(str(stored["generated_at"]))
            except (KeyError, ValueError):
                floor = None
            if floor is not None:
                if generated_at < floor:
                    raise StoreUnavailable("unreachable", "rollback")
                if generated_at == floor:
                    if stored.get("sha256") != digest:
                        raise StoreUnavailable("unreachable", "generation_reused")
                    return parse()
            index = parse()
            row.value = state
            row.updated_at = datetime.now(UTC)
            await db.commit()
            return index

    async def status(self) -> tuple[StoreStatus, StoreIndex | None]:
        """The catalog's view: the index, or why there is none."""
        try:
            return "ok", await self.index()
        except StoreUnavailable as exc:
            return exc.status, None

    async def offer(self, package_id: str, version: str) -> StoreOffer:
        """The version in the current offer that this instance can install.

        409 ``store_unavailable`` when the store is off or unreadable, ``not_offered``
        when the version is not in the index or the package cannot come from the store,
        ``requires_newer_cognis`` when this Cognis is too old for it.
        """
        check_package_id(package_id)
        check_version(version)
        try:
            index = await self.index()
        except StoreUnavailable as exc:
            raise PackageError(
                409, "store_unavailable", "Cognis Store isn't reachable right now."
            ) from exc
        package = index.package(package_id)
        entry = package.version(version) if package is not None else None
        if package is None or entry is None or not package.store_package or entry.archive is None:
            raise PackageError(409, "not_offered", "Cognis Store doesn't offer this version.")
        if entry.install_blocked is not None:
            raise requires_newer_cognis(entry.requires_cognis)
        return StoreOffer(package, entry, entry.archive)

    async def download(self, offer: StoreOffer) -> bytes:
        """The archive of an offered version: exact size, verified digest (before any unpacking)."""
        archive = offer.archive
        if archive.size > MAX_PACKAGE_BYTES:
            raise PackageError(413, "archive_too_large", "The app archive is larger than 20 MB.")
        try:
            fetched = await self.transport.get(
                f"/v1/packages/{offer.package.id}/{offer.version.version}.cognispkg",
                limit=archive.size,
                operation="archive",
            )
        except StoreUnavailable as exc:
            if exc.reason == "too_large":
                raise PackageError(
                    409, "store_mismatch", "The app from Cognis Store doesn't match its listing."
                ) from exc
            raise PackageError(
                409, "store_unavailable", "Cognis Store isn't reachable right now."
            ) from exc
        if len(fetched.body) != archive.size or (
            hashlib.sha256(fetched.body).hexdigest() != archive.sha256
        ):
            logger.warning(
                "official store archive refused package_id=%s version=%s reason=digest",
                offer.package.id,
                offer.version.version,
            )
            raise PackageError(
                409, "store_mismatch", "The app from Cognis Store doesn't match its listing."
            )
        return fetched.body

    async def media(
        self,
        package: IndexPackage,
        version: IndexVersion,
        name: str,
        kinds: tuple[MediaKind, ...],
    ) -> bytes:
        """A listed media file within the tightest limit of its kinds, digest checked first."""
        entry = version.media[name]
        limit = min(entry.size, *(store_media_limit(name, kind) for kind in kinds))
        return await self._listed_media(
            f"/v1/media/{package.id}/{version.version}/{name}",
            entry,
            limit,
            f"package_id={package.id} version={version.version}",
        )

    async def publisher_avatar(self, publisher_id: str, entry: IndexMedia) -> bytes:
        """A publisher's listed avatar within the avatar limit, digest checked first.

        ``publisher_id`` must already be a publisher of the verified index.
        """
        return await self._listed_media(
            f"/v1/publishers/{publisher_id}/avatar.png",
            entry,
            min(entry.size, PUBLISHER_AVATAR_LIMIT),
            f"publisher_id={publisher_id}",
        )

    async def _listed_media(self, path: str, entry: IndexMedia, limit: int, what: str) -> bytes:
        if entry.size > limit:
            raise PackageError(404, "media_not_found", "Store media not found.")
        try:
            fetched = await self.transport.get(path, limit=limit, operation="media")
        except StoreUnavailable as exc:
            raise PackageError(404, "media_not_found", "Store media not found.") from exc
        if len(fetched.body) != entry.size or (
            hashlib.sha256(fetched.body).hexdigest() != entry.sha256
        ):
            logger.warning("official store media refused %s reason=digest", what)
            raise PackageError(404, "media_not_found", "Store media not found.")
        return fetched.body

    async def aclose(self) -> None:
        """Close the transport."""
        await self.transport.aclose()
