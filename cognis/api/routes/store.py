"""Authenticated Store API: browse, publish, install, update and remove packages.

Mutations act for the signed-in person (a session or their API key), who counts as
the owner's consent for Get and accept; agents reach the same operations through the
package tools. Viewer accounts are read-only.
"""

from __future__ import annotations

from collections.abc import Awaitable

from fastapi import APIRouter, Request, Response

from cognis.api.common import api_exception, forbid_mutation_for_viewer, require_current_user
from cognis.api.package_models import (
    StoreAudienceChange,
    StoreAudienceRef,
    StoreCatalog,
    StoreExportResult,
    StoreInstallRequest,
    StoreListing,
    StoreOfferRequest,
    StoreProduct,
    StorePublishRequest,
    StorePublishResult,
    StoreRemoveRequest,
    StoreUpdateRequest,
    StoreUpdateResult,
    StoreVisibilityRequest,
)
from cognis.core.packages.audiences import ExpectedAudience
from cognis.core.packages.catalog import StoreCatalogService
from cognis.core.packages.planner import PackageError
from cognis.core.packages.service import PackageService

router = APIRouter(prefix="/api/v1/store", tags=["store"])


def _service(request: Request) -> StoreCatalogService:
    service: StoreCatalogService = request.app.state.store_catalog_service
    return service


def _packages(request: Request) -> PackageService:
    return _service(request).packages


async def _call[T](operation: Awaitable[T]) -> T:
    try:
        return await operation
    except PackageError as exc:
        raise api_exception(exc.status, exc.code, exc.message, details=exc.details) from exc


@router.get("/catalog")
async def store_catalog(request: Request) -> StoreCatalog:
    """Return categories, the featured listing and the caller's catalog."""
    user = require_current_user(request)
    return await _call(_service(request).catalog(user.email))


@router.get("/packages/{package_id}")
async def store_product(request: Request, package_id: str) -> StoreProduct:
    """Return the product page for one listed package, or 404 when the caller cannot see it."""
    user = require_current_user(request)
    product = await _call(_service(request).product(user.email, package_id))
    if product is None:
        raise api_exception(404, "package_not_found", "Package not found.")
    return product


@router.get("/packages/{package_id}/versions/{version}/media/{path:path}")
async def store_media(request: Request, package_id: str, version: str, path: str) -> Response:
    """Serve a version-pinned Store image; SVG is sandboxed."""
    user = require_current_user(request)
    media = await _service(request).media(user.email, package_id, version, path)
    if media is None:
        raise api_exception(404, "media_not_found", "Store media not found.")
    headers = {
        "Cache-Control": "private, max-age=31536000, immutable" if media.immutable else "no-store"
    }
    if media.content_type == "image/svg+xml":
        headers["Content-Security-Policy"] = "sandbox"
    return Response(media.content, media_type=media.content_type, headers=headers)


@router.get("/media/publisher/{publisher_id}")
async def official_store_publisher_media(request: Request, publisher_id: str) -> Response:
    """Serve a Cognis Store publisher's avatar through this Cognis."""
    require_current_user(request)
    media = await _service(request).publisher_avatar(publisher_id)
    if media is None:
        raise api_exception(404, "media_not_found", "Store media not found.")
    headers = {"Cache-Control": "private, max-age=3600", "Content-Security-Policy": "sandbox"}
    return Response(media.content, media_type=media.content_type, headers=headers)


@router.get("/media/store/{package_id}/{version}/{name}")
async def official_store_media(
    request: Request, package_id: str, version: str, name: str
) -> Response:
    """Serve an image of Cognis Store or of another instance through this Cognis.

    Readers never contact either.
    """
    user = require_current_user(request)
    media = await _service(request).store_media(user.email, package_id, version, name)
    if media is None:
        raise api_exception(404, "media_not_found", "Store media not found.")
    headers = {"Cache-Control": "private, max-age=3600"}
    if media.content_type == "image/svg+xml":
        headers["Content-Security-Policy"] = "sandbox"
    return Response(media.content, media_type=media.content_type, headers=headers)


async def _own_listing(request: Request, email: str, package_id: str) -> StoreListing:
    listing = await _service(request).listing(email, package_id)
    if listing is None:
        raise api_exception(404, "package_not_found", "Package not found.")
    return listing


@router.post("/publish")
async def publish_package(request: Request, body: StorePublishRequest) -> StorePublishResult:
    """Validate an archive artifact and publish it; ``validate_only`` publishes nothing.

    A failing report is 422 ``validation_failed`` with the report in its details,
    except when only validating, which returns the report.
    """
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    result = await _call(
        _packages(request).store.publish(
            user.email,
            body.archive_artifact_id,
            body.visibility,
            body.targets,
            validate_only=body.validate_only,
        )
    )
    listing = None
    if result.published:
        assert result.report.package_id is not None
        listing = await _own_listing(request, user.email, result.report.package_id)
    return StorePublishResult(report=result.report, listing=listing)


@router.patch("/packages/{package_id}/visibility")
async def set_package_visibility(
    request: Request, package_id: str, body: StoreVisibilityRequest
) -> StoreListing:
    """Change who sees the package (its publisher only). Existing audiences stay."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    await _call(
        _packages(request).store.set_visibility(
            user.email, package_id, body.visibility, body.targets, body.version
        )
    )
    return await _own_listing(request, user.email, package_id)


@router.patch("/packages/{package_id}/offer", status_code=204)
async def set_package_offer(request: Request, package_id: str, body: StoreOfferRequest) -> Response:
    """Offer the package to trusted Cognis instances, or end that (its publisher only)."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    await _call(_packages(request).store.set_offered(user.email, package_id, body.offered))
    return Response(status_code=204)


@router.post("/packages/{package_id}/versions/{version}/withdraw", status_code=204)
async def withdraw_version(request: Request, package_id: str, version: str) -> Response:
    """Withdraw a version (its publisher only): no new installs, never published again."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    await _call(_packages(request).store.withdraw(user.email, package_id, version))
    return Response(status_code=204)


@router.post("/packages/{package_id}/versions/{version}/export")
async def export_version(request: Request, package_id: str, version: str) -> StoreExportResult:
    """The source file of a visible release: the publisher's own source revision, or a
    copy of the archive the caller owns. Importing it again is ``package_release``."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    artifact_id, _version = await _call(
        _packages(request).store.export(user.email, package_id, version)
    )
    return StoreExportResult(artifact_id=artifact_id)


@router.post("/packages/{package_id}/install")
async def install_package(
    request: Request, package_id: str, body: StoreInstallRequest
) -> StoreProduct:
    """Get a release for oneself, or make it available to a project or everyone."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    await _call(
        _packages(request).store.install(
            user.email,
            package_id,
            body.version,
            body.audience.type,
            body.audience.id,
            release_digest=body.release_digest,
        )
    )
    product = await _call(_service(request).product(user.email, package_id))
    if product is None:
        raise api_exception(404, "package_not_found", "Package not found.")
    return product


@router.post("/packages/{package_id}/update")
async def update_package(
    request: Request, package_id: str, body: StoreUpdateRequest
) -> StoreUpdateResult:
    """Move the audiences the caller manages to a release; ``accept`` OKs a pending one."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    if body.accept and body.expected is None:
        raise api_exception(
            422, "expected_required", "Say which audiences you reviewed before accepting."
        )
    changes = await _call(
        _packages(request).store.update(
            user.email,
            package_id,
            body.version,
            accept=body.accept,
            expected=[
                ExpectedAudience(item.audience.type, item.audience.id, item.from_version)
                for item in body.expected or []
            ]
            if body.accept
            else None,
        )
    )
    return StoreUpdateResult(
        package_id=package_id,
        version=body.version,
        changes=[
            StoreAudienceChange(
                audience=StoreAudienceRef(
                    type=change.audience_type,
                    id=change.audience_ref if change.audience_type == "project" else None,
                ),
                version=change.version,
                pending_version=change.pending_version,
                outcome=change.outcome,
            )
            for change in changes
        ],
    )


@router.post("/packages/{package_id}/remove", status_code=204)
async def remove_package(request: Request, package_id: str, body: StoreRemoveRequest) -> Response:
    """Remove an audience the caller manages."""
    user = require_current_user(request)
    forbid_mutation_for_viewer(request)
    await _call(
        _packages(request).store.lifecycle.remove(
            user.email, package_id, body.audience.type, body.audience.id
        )
    )
    return Response(status_code=204)
