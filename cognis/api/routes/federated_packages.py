"""Packages offered to other instances (docs/specs/08-federation.md, 13.2).

An instance asks for itself, never for a person. One that this instance does not trust gets
an empty listing and 404 for every file, exactly like the callers of an instance where
nobody offers anything.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from cognis.api.federation import not_found, verified_request
from cognis.core.federation.package_api import PACKAGES_PATH
from cognis.core.federation.tokens import VerifiedRequest
from cognis.core.packages.offers import PackageOffers

# Between instances, so it is specified there and not in this instance's OpenAPI file.
router = APIRouter(prefix=PACKAGES_PATH, include_in_schema=False)

_NOT_STORED = {"Cache-Control": "no-store"}
Caller = Annotated[VerifiedRequest, Depends(verified_request(allow_instance_subject=True))]


def _offers(request: Request) -> PackageOffers:
    offers: PackageOffers = request.app.state.package_service.store.offers
    return offers


def _file(content: bytes | None) -> Response:
    if content is None:
        raise not_found()
    return Response(content, media_type="application/octet-stream", headers=_NOT_STORED)


@router.get("")
async def offered_packages(request: Request, caller: Caller) -> Response:
    """List what people here offer to the calling instance."""
    listing = await _offers(request).listing(caller.issuer)
    return Response(listing, media_type="application/json", headers=_NOT_STORED)


@router.get("/{package_id}/{version}/archive")
async def offered_archive(
    request: Request, package_id: str, version: str, caller: Caller
) -> Response:
    """Return the archive of an offered release."""
    return _file(await _offers(request).archive(caller.issuer, package_id, version))


@router.get("/{package_id}/{version}/media/{name}")
async def offered_media(
    request: Request, package_id: str, version: str, name: str, caller: Caller
) -> Response:
    """Return a picture of an offered release by its name in the listing."""
    return _file(await _offers(request).media(caller.issuer, package_id, version, name))
