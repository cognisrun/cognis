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
"""

from __future__ import annotations

import asyncio
from typing import Any

import sqlalchemy as sa

from cognis.core.packages import releases
from cognis.core.packages.audiences import (
    AudienceChange,
    ExpectedAudience,
    PackageLifecycle,
    audience_key,
    manages_audience,
    require_consent,
)
from cognis.core.packages.manifest import bundled_packages
from cognis.core.packages.planner import PackageError
from cognis.core.packages.store_client import (
    RESERVED_PUBLISHERS,
    OfficialStoreClient,
    StoreStatus,
)
from cognis.store.models import PackageAudienceRow, PackageVersionRow


class StoreOperations:
    """The caller-facing operations on instance and store packages (B4, B5, B7, C4)."""

    def __init__(
        self, session_factory: Any, artifact_store: Any, official_store: OfficialStoreClient
    ) -> None:
        self.factory = session_factory
        self.artifact_store = artifact_store
        self.official_store = official_store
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

    async def _import(self, package_id: str, version: str, release_digest: str | None) -> None:
        """The current offer, the reviewed digest, then the fetched release (C3)."""
        offer = await self.official_store.offer(package_id, version)
        if release_digest is not None and release_digest != offer.archive.sha256:
            raise PackageError(
                409, "pending_changed", "This app changed since you looked at it. Look again."
            )
        await releases.import_store_release(
            self.factory, self.artifact_store, self.official_store, offer
        )

    async def _manages_any(self, actor: str, package_id: str) -> bool:
        async with self.factory() as db:
            for audience in await db.scalars(
                sa.select(PackageAudienceRow).where(
                    PackageAudienceRow.package_id == package_id,
                    PackageAudienceRow.removed_at.is_(None),
                )
            ):
                if await manages_audience(db, actor, audience.audience_type, audience.audience_ref):
                    return True
        return False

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
        if await self.from_store(package_id):
            ref = audience_key(audience_type, audience_ref, actor)
            if audience_type == "user":
                require_consent(agent_id, creation_origin)
            async with self.factory() as db:
                if not await manages_audience(db, actor, audience_type, ref):
                    raise PackageError(
                        403, "forbidden", "You can't install apps for this audience."
                    )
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
        if version is not None:
            versions = [version]
        else:
            async with self.factory() as db:
                versions = [
                    str(item.version)
                    for item in sorted(
                        await db.scalars(
                            sa.select(PackageVersionRow).where(
                                PackageVersionRow.package_id == package_id,
                                PackageVersionRow.source == "instance",
                                PackageVersionRow.published_by == actor,
                                PackageVersionRow.withdrawn_at.is_(None),
                            )
                        ),
                        key=lambda item: releases.version_key(item.version),
                        reverse=True,
                    )
                ]
            if not versions:
                raise PackageError(404, "package_not_found", "This app is not available.")
        for item in versions:
            await releases.set_visibility(
                self.factory, actor, package_id, item, visibility, targets
            )
        return versions

    async def withdraw(self, actor: str, package_id: str, version: str) -> None:
        """Tombstone a release the actor published."""
        await releases.withdraw(self.factory, actor, package_id, version)

    async def export(
        self, actor: str, package_id: str, version: str, *, agent_id: str | None = None
    ) -> str:
        """Write a release the actor can see to a new artifact they own; return its ID."""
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
        if await self.from_store(package_id):
            if accept:
                require_consent(agent_id, creation_origin)
                # Database only: what waits must be what was reviewed before the store
                # is asked. accept_pending checks it again under the fence.
                await self.lifecycle.check_pending(actor, package_id, version, expected=expected)
                offer = await self.official_store.offer(package_id, version)
                await releases.fetched_store_release(self.factory, offer)
            else:
                if not await self._manages_any(actor, package_id):
                    # Nothing of this app is the actor's to move, as for B5: no request.
                    return []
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
