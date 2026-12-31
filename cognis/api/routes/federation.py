"""Routes for other Cognis instances (docs/specs/08-federation.md, section 6).

They are public to the session middleware, because other instances have no session here.
"""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response

from cognis.api.common import api_exception
from cognis.api.compression import etag_matches
from cognis.api.federation import (
    federation_service,
    not_found,
    open_runtime,
    rate_limited,
    verified_request,
)
from cognis.api.proxy import trusted_client_ip
from cognis.core.federation.discovery import DISCOVERY_LIFETIME_SECONDS, DISCOVERY_PATH
from cognis.core.federation.events import (
    DIRECTORY_PATH,
    EVENTS_PATH,
    GRANTS_PATH,
    INVALID_EVENT_CODE,
    MAX_EVENT_BYTES,
    PROFILES_PATH,
    RESOURCE_ID_PATTERN,
    RESOURCES_PATH,
    EventKind,
    FederationEvent,
    ResourceType,
)
from cognis.core.federation.gate import FederationInactiveError, FederationRateLimitedError
from cognis.core.federation.identity import FederatedHandle
from cognis.core.federation.login_protocol import MAX_EXCHANGE_BYTES, TOKEN_PATH, CodeExchange
from cognis.core.federation.login_provider import InvalidGrantError, LoginProvider
from cognis.core.federation.sharing import FederationSharing
from cognis.core.federation.tokens import FederationAuthError, VerifiedRequest, read_body
from cognis.core.federation.webfinger import (
    WEBFINGER_MEDIA_TYPE,
    WEBFINGER_PATH,
    webfinger_answer,
)
from cognis.core.federation.wire import load_json_object

# The contract between instances is the specification, not this instance's OpenAPI file.
router = APIRouter(include_in_schema=False)


# For one caller only, and an outdated copy would hide a later change.
_NOT_STORED = {"Cache-Control": "no-store"}


def _sharing(request: Request) -> FederationSharing:
    sharing: FederationSharing = request.app.state.federation_sharing
    return sharing


@router.get(DISCOVERY_PATH)
async def discovery(request: Request) -> Response:
    """Publish this instance's keys and versions."""
    runtime = await open_runtime(request)
    document, etag = await runtime.discovery()
    # Private: a copy from a shared cache would be older than its receiver counts, and could
    # lack a key that a rotation already signs with.
    cache_control = f"private, max-age={DISCOVERY_LIFETIME_SECONDS}"
    headers = {"Cache-Control": cache_control, "ETag": etag}
    if etag_matches(request.headers.get("if-none-match", ""), etag):
        return Response(status_code=304, headers=headers)
    return Response(document, media_type="application/json", headers=headers)


@router.get(WEBFINGER_PATH)
async def webfinger(
    request: Request, resource: Annotated[list[str] | None, Query()] = None
) -> JSONResponse:
    """Tell anybody which person here an ``acct:`` address names (RFC 7033).

    Without the CORS header of the RFC: whoever asks is a server, and a web page must not use
    its visitor's browser to ask an instance that only their network reaches.
    """
    await open_runtime(request)
    person = None
    if resource is not None and len(resource) == 1:
        person = await _sharing(request).short_handles.person_at(resource[0])
    if person is None:
        raise not_found()
    return JSONResponse(
        webfinger_answer(person), media_type=WEBFINGER_MEDIA_TYPE, headers=_NOT_STORED
    )


@router.post(TOKEN_PATH)
async def redeem_login_code(request: Request) -> JSONResponse:
    """Tell another instance who signed in there, for the code that the person's browser got.

    Its proof is part of the form (``private_key_jwt``), so this is the one route here that
    reads the body of an unproven caller. The answer never says why a code does not work.
    """
    runtime = federation_service(request).runtime
    if runtime is None:
        raise not_found()
    body = await read_body(request.stream(), MAX_EXCHANGE_BYTES)
    try:
        exchange = None if body is None else CodeExchange.parse(body)
    except ValueError:
        exchange = None
    try:
        # Without a usable form there is no proof either.
        issuer = await runtime.gate.admit_login(
            exchange.assertion if exchange else "", client_ip=trusted_client_ip(request)
        )
    except FederationInactiveError:
        raise not_found() from None
    except FederationRateLimitedError:
        raise rate_limited() from None
    except FederationAuthError:
        raise api_exception(401, "unauthorized", "Unauthorized") from None
    assert exchange is not None
    provider: LoginProvider = request.app.state.login_provider
    try:
        token = await provider.redeem(issuer, exchange)
    except InvalidGrantError:
        raise api_exception(400, "invalid_grant", "The code is not valid") from None
    return JSONResponse({"id_token": token}, headers=_NOT_STORED)


@router.post(EVENTS_PATH)
async def receive_event(
    request: Request,
    caller: Annotated[
        VerifiedRequest,
        Depends(verified_request(max_body_bytes=MAX_EVENT_BYTES, allow_instance_subject=True)),
    ],
) -> JSONResponse:
    """Store an event. The answer never depends on whether its recipient exists."""
    try:
        event = FederationEvent.model_validate(load_json_object(caller.body))
    except ValueError:
        raise api_exception(400, INVALID_EVENT_CODE, "The event is not valid") from None
    service = federation_service(request)
    if event.kind is EventKind.RESOURCE_ACTIVITY:
        service.note_activity(caller.issuer, event)
    elif not await service.intake.accept(caller.issuer, event):
        raise rate_limited()
    return JSONResponse({"status": "accepted"}, status_code=202)


@router.get(f"{RESOURCES_PATH}/{{resource_type}}/{{resource_id}}")
async def resource_metadata(
    request: Request,
    resource_type: str,
    resource_id: str,
    caller: Annotated[VerifiedRequest, Depends(verified_request())],
) -> JSONResponse:
    """Tell a person on another instance the state of one resource of theirs."""
    # ``verified_request`` refuses the instance itself as a subject.
    assert isinstance(caller.subject, FederatedHandle)
    if (
        resource_type not in ResourceType.__members__.values()
        or re.fullmatch(RESOURCE_ID_PATTERN, resource_id) is None
    ):
        raise not_found()
    resource = await federation_service(request).read_resource(
        caller.issuer, caller.subject.username, ResourceType(resource_type), resource_id
    )
    if resource is None:
        raise not_found()
    return JSONResponse(resource.model_dump(mode="json", exclude_none=True), headers=_NOT_STORED)


@router.get(
    f"{PROFILES_PATH}/{{username}}",
    dependencies=[Depends(verified_request(allow_instance_subject=True))],
)
async def profile(request: Request, username: str) -> JSONResponse:
    """Describe a person here who may be found, by exact username."""
    found = await _sharing(request).profiles.read(username)
    if found is None:
        raise not_found()
    return JSONResponse(found.model_dump(mode="json"), headers=_NOT_STORED)


@router.get(
    f"{PROFILES_PATH}/{{username}}/avatar",
    dependencies=[Depends(verified_request(allow_instance_subject=True))],
)
async def profile_avatar(request: Request, username: str) -> Response:
    """Return the picture of a person here who may be found."""
    picture = await _sharing(request).profiles.read_avatar(username)
    if picture is None:
        raise not_found()
    return Response(picture, media_type="image/webp", headers=_NOT_STORED)


@router.get(DIRECTORY_PATH)
async def directory(
    request: Request,
    caller: Annotated[VerifiedRequest, Depends(verified_request(allow_instance_subject=True))],
    after: str | None = None,
) -> JSONResponse:
    """List the people here who chose it, for an instance that this one trusts."""
    page = await _sharing(request).profiles.directory(caller.issuer, after)
    if page is None:
        raise not_found()
    return JSONResponse(page.model_dump(mode="json"), headers=_NOT_STORED)


@router.post(f"{GRANTS_PATH}/{{grant_id}}/decline")
async def decline_grant(
    request: Request,
    grant_id: str,
    caller: Annotated[VerifiedRequest, Depends(verified_request())],
) -> JSONResponse:
    """Let a person on another instance refuse what was shared with them. Repeatable."""
    assert isinstance(caller.subject, FederatedHandle)
    if re.fullmatch(RESOURCE_ID_PATTERN, grant_id) is None:
        raise not_found()
    status = await _sharing(request).grants.decline(
        caller.issuer, caller.subject.username, grant_id
    )
    if status is None:
        raise not_found()
    return JSONResponse({"status": status}, headers=_NOT_STORED)
