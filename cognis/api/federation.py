"""How federation routes get their requests: checked, verified, and refused uniformly.

Every route that another instance calls takes its caller from :func:`verified_request`
and never reads the request itself.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import HTTPException, Request
from starlette.requests import ClientDisconnect

from cognis.api.common import api_exception
from cognis.api.proxy import trusted_client_ip
from cognis.core.federation.gate import FederationInactiveError, FederationRateLimitedError
from cognis.core.federation.service import FederationRuntime, FederationService
from cognis.core.federation.tokens import FederationAuthError, InboundRequest, VerifiedRequest


def federation_service(request: Request) -> FederationService:
    """Return the application's federation service."""
    service: FederationService = request.app.state.federation
    return service


def not_found() -> HTTPException:
    """The answer of a route that does not exist: for inactive federation, unknown
    resources, and resources that the caller may not know about."""
    return HTTPException(status_code=404)


def rate_limited() -> HTTPException:
    """The answer to a caller that has to come back later."""
    return api_exception(429, "rate_limited", "Too many requests")


async def open_runtime(request: Request) -> FederationRuntime:
    """Return the runtime for a request that needs no proof of identity."""
    runtime = federation_service(request).runtime
    if runtime is None:
        raise not_found()
    try:
        await runtime.gate.open_for(trusted_client_ip(request))
    except FederationInactiveError:
        raise not_found() from None
    except FederationRateLimitedError:
        raise rate_limited() from None
    return runtime


def verified_request(
    *, max_body_bytes: int = 0, allow_instance_subject: bool = False
) -> Callable[[Request], Awaitable[VerifiedRequest]]:
    """Build a dependency that proves who sent the request (spec section 6.3).

    The result holds the sender and the only trustworthy copy of the body. The sender is
    not authorized for anything yet. Raises 404 while federation is not active, 401 for
    every failed check, and 429 above a rate limit. Only the events, profile, directory and
    package routes may set ``allow_instance_subject``.
    """

    async def verify(request: Request) -> VerifiedRequest:
        runtime = federation_service(request).runtime
        if runtime is None:
            raise not_found()
        try:
            return await runtime.gate.admit(
                InboundRequest(
                    method=request.method,
                    # The token binds the path as it was sent, before any decoding.
                    raw_path=request.scope["raw_path"],
                    query_string=request.scope["query_string"],
                    headers=request.scope["headers"],
                    client_ip=trusted_client_ip(request),
                    body=request.stream(),
                ),
                max_body_bytes=max_body_bytes,
                allow_instance_subject=allow_instance_subject,
            )
        except FederationInactiveError:
            raise not_found() from None
        except FederationAuthError:
            raise api_exception(401, "unauthorized", "Unauthorized") from None
        except FederationRateLimitedError:
            raise rate_limited() from None
        except ClientDisconnect:
            # The caller left, so nobody reads this answer.
            raise api_exception(400, "incomplete_request", "The request ended early") from None

    return verify
