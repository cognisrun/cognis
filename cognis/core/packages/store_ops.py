"""Publish, export, withdraw, install, update and remove packages for one person.

Transport-neutral: the Store routes and the package tools call these methods, so
both apply the same checks. The lifecycle rules (fence, audiences, coverage) stay in
:mod:`releases` and :mod:`audiences`; this module only composes them for a caller.

Install and update of a Cognis Store package go through one admission order (C4):
authorization and consent, then the current offer of the verified index, then
:func:`releases.import_store_release`, then the unchanged B5 path. Accepting a
waiting update checks consent and the exact waiting audiences, then the current
offer, then requires the release fetched when the update was staged; it never
imports. A refused caller never causes a request to the store.

A package of another Cognis instance (``fed.*``, spec 08, 13.2) goes the same way, with
:class:`InstanceCatalogs` in place of the store client.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa

from cognis.core.federation.identity import origin_authority
from cognis.core.packages import releases
from cognis.core.packages.audiences import (
    AudienceChange,
    ExpectedAudience,
    PackageLifecycle,
    audience_key,
    manages_audience,
    require_consent,
)
from cognis.core.packages.federated_release import is_federated
from cognis.core.packages.instance_catalogs import InstanceCatalogs, RemotePackage
from cognis.core.packages.manifest import bundled_packages
from cognis.core.packages.offers import PackageOffers
from cognis.core.packages.planner import PackageError
from cognis.core.packages.store_client import (
    RESERVED_PUBLISHERS,
    OfficialStoreClient,
    StoreStatus,
    check_version,
)
from cognis.store.models import PackageAudienceRow, PackageVersionRow

if TYPE_CHECKING:
    from cognis.core.federation.service import FederationService


def _remote_listing(package: RemotePackage) -> dict[str, Any]:
    shown = package.entry.shown
    return {
        "package_id": package.entry.id,
        "source": "federated",
        "instance": package.instance,
        "kind": package.entry.kind,
        "name": shown.name,
        "summary": shown.summary,
        "tagline": shown.store.tagline,
        "category": shown.store.category,
        "publisher": {
            "name": package.publisher_name,
            "handle": package.publisher_handle,
            "verified": False,
        },
        "reviewed_by_cognis_store": False,
        "latest_version": shown.version,
        "versions": [
            {
                "version": item.version,
                "released_at": item.released_at.isoformat() if item.released_at else None,
                "requires_cognis": item.requires_cognis,
                "install_blocked": item.install_blocked,
            }
            for item in package.entry.versions
        ],
    }


class StoreOperations:
    """The caller-facing operations on instance and store packages (B4, B5, B7, C4)."""

    def __init__(
        self,
        session_factory: Any,
        artifact_store: Any,
        official_store: OfficialStoreClient,
        federation: FederationService | None = None,
    ) -> None:
        self.factory = session_factory
        self.artifact_store = artifact_store
        self.official_store = official_store
        self.instances = InstanceCatalogs(session_factory, federation)
        self.offers = PackageOffers(session_factory, artifact_store, federation)
        self.lifecycle = PackageLifecycle(session_factory, artifact_store)

    async def local_package_ids(self) -> set[str]:
        """IDs of the bundled and instance packages; the store cannot offer these."""
        bundled = set(await asyncio.to_thread(bundled_packages))
        async with self.factory() as db:
            rows = await db.scalars(
                sa.select(PackageVersionRow.package_id)
                .where(PackageVersionRow.source != "store")
                .distinct()
            )
            return bundled | set(rows)

    async def from_store(self, package_id: str) -> bool:
        """Whether a package can only come from Cognis Store.

        Not a bundled or instance package, and its publisher is one the store may use.
        """
        publisher = package_id.rpartition(".")[0]
        if RESERVED_PUBLISHERS.fullmatch(publisher):
            return False
        return package_id not in await self.local_package_ids()

    async def store_listings(
        self, package_id: str | None = None
    ) -> tuple[StoreStatus, list[dict[str, Any]]]:
        """Store packages as agents read them: listing metadata of the current offer.

        No config schema or brief: those come from the release once it is fetched and
        the caller has an audience of it (``package_get``).
        """
        status, index = await self.official_store.status()
        if index is None:
            return status, []
        local = await self.local_package_ids()
        listings: list[dict[str, Any]] = []
        for entry in index.packages:
            if (package_id is not None and entry.id != package_id) or (
                not entry.store_package or entry.id in local
            ):
                continue
            shown = entry.shown
            publisher = index.publishers.get(entry.publisher)
            listings.append(
                {
                    "package_id": entry.id,
                    "source": "store",
                    "kind": entry.kind,
                    "name": shown.name,
                    "summary": shown.summary,
                    "tagline": shown.store.tagline,
                    "category": shown.store.category,
                    "publisher": {
                        "id": entry.publisher,
                        "name": publisher.name if publisher is not None else entry.publisher,
                        "verified": publisher is not None and publisher.verified,
                    },
                    "latest_version": shown.version,
                    "install_blocked": shown.install_blocked,
                    "versions": [
                        {
                            "version": item.version,
                            "released_at": item.released_at.isoformat()
                            if item.released_at is not None
                            else None,
                            "release_digest": item.archive.sha256
                            if item.archive is not None
                            else None,
                            "requires_cognis": item.requires_cognis,
                            "install_blocked": item.install_blocked,
                            "executable": item.executable,
                            "capabilities": [
                                capability.model_dump(mode="json")
                                for capability in item.capabilities
                            ],
                        }
                        for item in entry.versions
                    ],
                }
            )
        return status, listings

    async def instance_listings(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """The trusted instances and what they offer, as agents read it.

        No capabilities: nobody read the archives yet (:meth:`instance_listing` does).
        """
        catalogs = await self.instances.catalogs()
        return [
            {"instance": origin_authority(item.origin), "status": item.status} for item in catalogs
        ], [_remote_listing(package) for item in catalogs for package in item.packages]

    async def instance_listing(self, package_id: str) -> dict[str, Any] | None:
        """One package of a trusted instance with what its newest usable version can do.

        That is read from its archive, which is downloaded for it. Raises the refusal when
        the instance does not answer or this Cognis cannot use the version.
        """
        package = await self.instances.package(package_id)
        if package is None:
            return None
        shown = package.entry.shown
        found = await self.instances.inspect(package, shown)
        return {
            **_remote_listing(package),
            "description_md": shown.description_md,
            "notes_md": shown.notes_md,
            "inspected": {
                "version": shown.version,
                "release_digest": found.release_digest,
                "requires_cognis": found.requires_cognis,
                "install_blocked": found.install_blocked,
                "executable": found.executable,
                "capabilities": found.capabilities,
            },
        }

    async def _import(self, package_id: str, version: str, release_digest: str | None) -> None:
        """The current offer, the reviewed digest, then the fetched release (C3)."""
        if is_federated(package_id):
            await releases.import_remote_release(
                self.factory,
                self.artifact_store,
                self.instances,
                await self.instances.offer(package_id, version),
                release_digest=release_digest,
            )
            return
        offer = await self.official_store.offer(package_id, version)
        if release_digest is not None and release_digest != offer.archive.sha256:
            raise PackageError(
                409, "pending_changed", "This app changed since you looked at it. Look again."
            )
        await releases.import_store_release(
            self.factory, self.artifact_store, self.official_store, offer
        )

    async def _fetched(self, package_id: str) -> bool:
        """Whether a package has to be fetched from elsewhere before it can be installed."""
        return is_federated(package_id) or await self.from_store(package_id)

    async def _managed(self, actor: str, package_id: str) -> list[PackageAudienceRow]:
        async with self.factory() as db:
            return [
                audience
                for audience in await db.scalars(
                    sa.select(PackageAudienceRow).where(
                        PackageAudienceRow.package_id == package_id,
                        PackageAudienceRow.removed_at.is_(None),
                    )
                )
                if await manages_audience(db, actor, audience.audience_type, audience.audience_ref)
            ]

    async def install(
        self,
        actor: str,
        package_id: str,
        version: str,
        audience_type: str,
        audience_ref: str | None = None,
        *,
        release_digest: str | None = None,
        agent_id: str | None = None,
        creation_origin: str | None = None,
    ) -> PackageAudienceRow:
        """Get a release for oneself, or make it available to a project or everyone.

        ``release_digest``, when given, is the release the person was shown; another
        one is 409 ``pending_changed``.
        """
        if await self._fetched(package_id):
            ref = audience_key(audience_type, audience_ref, actor)
            if audience_type == "user":
                require_consent(agent_id, creation_origin)
            async with self.factory() as db:
                if not await manages_audience(db, actor, audience_type, ref):
                    raise PackageError(
                        403, "forbidden", "You can't install apps for this audience."
                    )
                if is_federated(package_id):
                    # Checked again under the fence; here it spares an archive for nobody.
                    await self.lifecycle.refuse_installed(db, package_id, audience_type, ref)
            await self._import(package_id, version, release_digest)
        return await self.lifecycle.install(
            actor,
            package_id,
            version,
            audience_type,
            audience_ref,
            release_digest=release_digest,
            agent_id=agent_id,
            creation_origin=creation_origin,
        )

    async def publish(
        self,
        actor: str,
        archive_artifact_id: str,
        visibility: str,
        targets: list[str],
        *,
        agent_id: str | None = None,
        validate_only: bool = False,
    ) -> releases.PublishResult:
        """Validate an archive and publish it; a failing report is 422 unless only validating."""
        result = await releases.publish(
            self.factory,
            self.artifact_store,
            actor,
            archive_artifact_id,
            visibility,
            targets,
            agent_id=agent_id,
            validate_only=validate_only,
        )
        if not result.report.ok and not validate_only:
            raise PackageError(
                422,
                "validation_failed",
                "The app did not pass the checks. Fix what the report lists and publish again.",
                details={"report": result.report.model_dump(mode="json")},
            )
        return result

    async def set_visibility(
        self,
        actor: str,
        package_id: str,
        visibility: str,
        targets: list[str],
        version: str | None = None,
    ) -> list[str]:
        """Change who sees one release, or every unwithdrawn release of the actor's package."""
        return await releases.set_visibility(
            self.factory, actor, package_id, version, visibility, targets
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
        """Offer a package of the actor's to trusted instances, or end the offer."""
        await self.offers.set_offered(
            actor, package_id, offered, agent_id=agent_id, creation_origin=creation_origin
        )

    async def withdraw(self, actor: str, package_id: str, version: str) -> None:
        """Tombstone a release the actor published."""
        await releases.withdraw(self.factory, actor, package_id, version)

    async def export(
        self, actor: str, package_id: str, version: str | None, *, agent_id: str | None = None
    ) -> tuple[str, str]:
        """The source file of a release the actor can see: ``(artifact_id, version)``."""
        return await releases.export(
            self.factory, self.artifact_store, actor, package_id, version, agent_id=agent_id
        )

    async def update(
        self,
        actor: str,
        package_id: str,
        version: str,
        *,
        accept: bool = False,
        expected: list[ExpectedAudience] | None = None,
        agent_id: str | None = None,
        creation_origin: str | None = None,
    ) -> list[AudienceChange]:
        """Move the audiences the actor manages to ``version``, or accept it.

        Without ``accept`` the version must be visible to the actor: audiences that
        gain no capability move at once, the others wait for an OK. With ``accept``
        only an update that was already waiting for exactly this version is
        accepted (owner consent first); it never stages a new one, so what the
        person was shown is what they approve. ``expected`` names the audiences they
        reviewed; the accept is refused when those are not exactly the waiting ones.
        """
        if await self._fetched(package_id):
            if accept:
                require_consent(agent_id, creation_origin)
                # Database only: what waits must be what was reviewed before the store
                # is asked. accept_pending checks it again under the fence.
                await self.lifecycle.check_pending(actor, package_id, version, expected=expected)
                if is_federated(package_id):
                    remote = await self.instances.offer(package_id, version)
                    await releases.fetched_remote_release(self.factory, remote)
                else:
                    offer = await self.official_store.offer(package_id, version)
                    await releases.fetched_store_release(self.factory, offer)
            else:
                managed = await self._managed(actor, package_id)
                if not managed:
                    # Nothing of this app is the actor's to move, as for B5: no request.
                    return []
                if is_federated(package_id):
                    check_version(version)
                    wanted = releases.version_key(version)
                    if all(wanted <= releases.version_key(row.version) for row in managed):
                        # Nothing moves back, so there is nothing to fetch.
                        return [
                            AudienceChange(
                                row.audience_id,
                                row.audience_type,
                                row.audience_ref,
                                row.version,
                                row.pending_version,
                                "unchanged",
                            )
                            for row in managed
                        ]
                await self._import(package_id, version, None)
        if accept:
            return await self.lifecycle.accept_pending(
                actor,
                package_id,
                version,
                expected=expected,
                agent_id=agent_id,
                creation_origin=creation_origin,
            )
        return await self.lifecycle.update(actor, package_id, version)
