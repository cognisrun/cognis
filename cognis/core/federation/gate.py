"""The one way into this instance for requests from other instances (spec 5.1, 6.3, 6.6)."""

from __future__ import annotations

from prometheus_client import Counter

from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.instances import InstanceStore
from cognis.core.federation.key_source import client_network
from cognis.core.federation.login_protocol import CLIENT_TOKEN_TYPE
from cognis.core.federation.policy import FederationPolicy, FederationState
from cognis.core.federation.tokens import (
    INSTANCE_SUBJECT,
    FederationAuthError,
    InboundRequest,
    RequestVerifier,
    VerifiedRequest,
)
from cognis.logging import get_logger
from cognis.security import RequestRateLimiter

logger = get_logger(__name__)

RATE_LIMITED = Counter(
    "cognis_federation_rate_limited_total",
    "Requests from other instances refused by a rate limit",
    ["scope"],
)

# One address usually serves one instance, and everyone behind a proxy that this
# installation does not trust shares one. So an address gets more than an instance does.
_CLIENT_FACTOR = 2


class FederationInactiveError(Exception):
    """Federation is not active at all, so its routes do not exist."""


class FederationRateLimitedError(Exception):
    """The caller sent too many requests."""


class RateLimit:
    """How often something may happen per minute and key, in this process.

    The limit can change per call.
    """

    def __init__(self, scope: str, *, counted: bool = True) -> None:
        """``counted`` is False when the public counters must not tell of a refusal."""
        self._scope = scope
        self._counted = counted
        self._limiter = RequestRateLimiter(read_requests_per_minute=0, max_state_entries=10_000)

    async def is_reached(self, key: str, per_minute: int) -> bool:
        """Whether :meth:`count` was called this often within the last minute."""
        self._limiter.update_limits(write_requests_per_minute=per_minute)
        if not await self._limiter.is_exhausted(user_key=key, method="POST"):
            return False
        RATE_LIMITED.labels(scope=self._scope).inc()
        return True

    async def count(self, key: str, per_minute: int) -> None:
        """Count something that is limited, without refusing it."""
        self._limiter.update_limits(write_requests_per_minute=per_minute)
        await self._limiter.allow(user_key=key, path="", method="POST")

    async def check(self, key: str, per_minute: int) -> None:
        """Count a request, or raise :class:`FederationRateLimitedError`."""
        self._limiter.update_limits(write_requests_per_minute=per_minute)
        # Reads and writes share one budget here, so all of them count as writes.
        if not await self._limiter.allow(user_key=key, path="", method="POST"):
            if self._counted:
                RATE_LIMITED.labels(scope=self._scope).inc()
            else:
                logger.info(
                    "Refused a request from another instance above the limit",
                    extra={"extra_data": {"scope": self._scope, "sender": key}},
                )
            raise FederationRateLimitedError


class FederationGate:
    """Admits requests from other instances."""

    def __init__(
        self,
        policy: FederationPolicy,
        verifier: RequestVerifier,
        login_verifier: RequestVerifier,
        instances: InstanceStore,
    ) -> None:
        """Every request asks ``policy`` again, so a change applies to the next one."""
        self._policy = policy
        self._verifier = verifier
        self._login_verifier = login_verifier
        self._instances = instances
        self._clients = RateLimit("client")
        self._issuers = RateLimit("instance")
        self._people = RateLimit("principal")
        # Apart from the others: strangers on the sign-in page of another instance make it
        # ask here. They must not use up what its people need for everything else, nor see in
        # the counters that it asked, because it asks only instances that it trusts.
        self._login_clients = RateLimit("login_client", counted=False)
        self._logins = RateLimit("login", counted=False)

    async def open_for(self, client_ip: str) -> FederationState:
        """Check what needs no proof of identity.

        Raises :class:`FederationInactiveError` or :class:`FederationRateLimitedError`.
        """
        state = await self._policy.read()
        if not state.active:
            raise FederationInactiveError
        await self._clients.check(
            client_network(client_ip), _CLIENT_FACTOR * state.inbound_requests_per_minute
        )
        return state

    async def admit(
        self, request: InboundRequest, *, max_body_bytes: int, allow_instance_subject: bool
    ) -> VerifiedRequest:
        """Return the proven sender and body. It is not yet authorized for anything.

        Also raises :class:`FederationAuthError`, which is the same for every reason.
        """
        state = await self.open_for(request.client_ip)
        verified = await self._verifier.verify(
            request, max_body_bytes=max_body_bytes, allow_instance_subject=allow_instance_subject
        )
        # Only a proven name is counted: anyone could use up the budget of a claimed one.
        await self._issuers.check(verified.issuer, state.inbound_requests_per_minute)
        if verified.subject != INSTANCE_SUBJECT:
            await self._people.check(str(verified.subject), state.principal_requests_per_minute)
        await self._instances.record_contact(verified.issuer)
        return verified

    async def admit_login(self, assertion: str, *, client_ip: str) -> InstanceOrigin:
        """Return the instance that asks who signed in here (spec section 16.2).

        Its assertion stands in place of a request token. Raises what :meth:`admit` raises.
        """
        state = await self._policy.read()
        if not state.active:
            raise FederationInactiveError
        await self._login_clients.check(
            client_network(client_ip), _CLIENT_FACTOR * state.inbound_requests_per_minute
        )
        proven = await self._login_verifier.verify_token(
            assertion, token_type=CLIENT_TOKEN_TYPE, claims=("sub",), client_ip=client_ip
        )
        if proven.claims["sub"] != proven.issuer:
            raise FederationAuthError
        await self._logins.check(proven.issuer, state.inbound_requests_per_minute)
        await self._instances.record_contact(proven.issuer)
        return proven.issuer
