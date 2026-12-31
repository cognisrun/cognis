"""The one HTTP client for calls to other instances (spec section 6.4)."""

from __future__ import annotations

import asyncio
import ssl
import time
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path

import httpx
from prometheus_client import Counter

from cognis.core.federation.destinations import PrivateDestinations, resolve_checked_addresses
from cognis.core.federation.discovery import (
    DISCOVERY_PATH,
    MAX_DISCOVERY_BYTES,
    DiscoveryDocument,
    parse_discovery_document,
)
from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.local import FederationUnavailableError, FederationUnavailableReason
from cognis.core.federation.tokens import RequestSigner, Subject, check_request_target
from cognis.core.pinned_transport import (
    DestinationRefusedError,
    PinnedDestinationTransport,
    create_tls_context,
)
from cognis.logging import get_logger

logger = get_logger(__name__)

_READ_TIMEOUT = 10.0
_LIMITS = httpx.Limits(max_connections=8, max_keepalive_connections=2, keepalive_expiry=15.0)
# An event stream keeps its connection. It has one of its own, or a few open documents would
# leave none for requests.
_LISTENING_LIMITS = httpx.Limits(max_connections=256, max_keepalive_connections=0)
_MAX_POOLS = 64
_CHUNK_BYTES = 64 * 1024
# A lookup that outlives its request keeps its thread, for up to 30 seconds with
# three dead DNS servers. The 32 discovery fetch slots can abandon one lookup every
# 5 seconds, so they hold at most 192 threads and leave some for other calls.
_RESOLVER_THREADS = 256

OUTBOUND_REQUESTS = Counter(
    "cognis_federation_outbound_requests_total",
    "Requests to other instances by outcome",
    ["outcome"],
)


class FederationUnreachableError(Exception):
    """The other instance could not be reached or did not answer acceptably.

    Every failure looks the same, so a caller cannot use lookups to map networks.
    The cause is for tracebacks only.
    """

    def __init__(self, *, unsent: bool = False) -> None:
        """``unsent`` says that nothing of the request can have arrived.

        It is for whoever must not repeat a request that may have had an effect, and never for
        anything that a person or another instance can see.
        """
        super().__init__("federation_unreachable")
        self.unsent = unsent


def load_tls_context(ca_file: Path | None) -> ssl.SSLContext:
    """Trust the public authorities, plus those in the operator's PEM bundle.

    Raises :class:`FederationUnavailableError` for a bundle that cannot be used.
    Going on with the public authorities alone would only fail later, on every call.
    """
    context = create_tls_context()
    if ca_file is not None:
        try:
            context.load_verify_locations(cafile=ca_file)
        except OSError as exc:  # also ssl.SSLError, for a file without certificates
            logger.error(
                "The federation CA file cannot be used; federation stays unavailable",
                extra={"extra_data": {"path": str(ca_file), "error": type(exc).__name__}},
            )
            raise FederationUnavailableError(FederationUnavailableReason.CA_INVALID) from exc
    return context


@dataclass(frozen=True, slots=True)
class FederationResponse:
    """A complete, size-limited answer from another instance."""

    status: int
    headers: httpx.Headers
    body: bytes


class _UnacceptableResponseError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class FederationHttpClient:
    """Sends requests to other instances, over checked connections only."""

    def __init__(
        self,
        *,
        private_destinations: PrivateDestinations,
        signer: RequestSigner | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        """Create the client.

        ``signer`` is needed for requests with a subject. ``ssl_context`` comes from
        :func:`load_tls_context`; None trusts the public authorities.
        """
        self._signer = signer
        # Attackers choose the names we resolve. A slow DNS server must block only
        # these threads, not the default pool that the whole controller shares.
        self._resolver = ThreadPoolExecutor(
            max_workers=_RESOLVER_THREADS, thread_name_prefix="federation-dns"
        )

        def check_destination(url: httpx.URL) -> tuple[str, ...]:
            if url.scheme != "https":
                raise ValueError("Instances are called over HTTPS only")
            host = url.raw_host.decode("ascii")
            return resolve_checked_addresses(
                f"[{host}]" if ":" in host else host, url.port or 443, private_destinations
            )

        def client(limits: httpx.Limits) -> httpx.AsyncClient:
            return httpx.AsyncClient(
                transport=PinnedDestinationTransport(
                    check_destination,
                    endpoint_name="Instance",
                    max_pools=_MAX_POOLS,
                    limits=limits,
                    ssl_context=ssl_context,
                    resolver=self._resolver,
                ),
                follow_redirects=False,
                trust_env=False,
                # Another instance must not store anything here, nor see what a third set.
                cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
                headers={"User-Agent": "Cognis-Federation", "Accept-Encoding": "identity"},
            )

        self._client = client(_LIMITS)
        self._listener = client(_LISTENING_LIMITS)

    async def _signed(
        self,
        origin: InstanceOrigin,
        method: str,
        target: str,
        subject: Subject | None,
        body: bytes,
        headers: Mapping[str, str] | None,
        read_timeout: float,
    ) -> httpx.Request:
        check_request_target(target)
        request = self._client.build_request(
            method,
            f"{origin}{target}",
            content=body,
            headers=dict(headers or {}),
            timeout=httpx.Timeout(connect=5.0, read=read_timeout, write=10.0, pool=5.0),
        )
        # The token binds the target, so a URL that httpx rewrites must not be sent.
        if request.url.raw_path != target.encode("ascii"):
            raise ValueError("The request target is not in normal form")
        if subject is not None:
            if self._signer is None:
                raise ValueError("A request with a subject needs a signer")
            await self._signer.refresh()
            token = self._signer.sign(
                audience=origin, subject=subject, method=request.method, target=target, body=body
            )
            request.headers["Authorization"] = f"Bearer {token}"
        return request

    @contextmanager
    def _reported(self, origin: InstanceOrigin, *, counted: bool = True) -> Iterator[None]:
        """Count and log a failure, and make all of them look the same to the caller."""
        started = time.monotonic()
        try:
            yield
        except (httpx.HTTPError, TimeoutError, _UnacceptableResponseError) as exc:
            reason = _failure_reason(exc)
            if counted:
                OUTBOUND_REQUESTS.labels(outcome=reason).inc()
            logger.info(
                "Could not reach another instance",
                extra={
                    "extra_data": {
                        "instance": origin,
                        "reason": reason,
                        "latency_ms": round((time.monotonic() - started) * 1000),
                    }
                },
            )
            raise FederationUnreachableError(unsent=isinstance(exc, _NEVER_CONNECTED)) from exc

    async def request(
        self,
        origin: InstanceOrigin,
        method: str,
        target: str,
        *,
        max_response_bytes: int,
        subject: Subject | None = None,
        body: bytes = b"",
        headers: Mapping[str, str] | None = None,
        timeout: float = 20.0,
        read_timeout: float = _READ_TIMEOUT,
        counted: bool = True,
        held: bool = False,
    ) -> FederationResponse:
        """Send one request and return the whole answer, whatever its status.

        ``target`` is the raw path and query and is sent byte for byte. A request
        with a ``subject`` is signed. ``timeout`` bounds the entire exchange, and
        ``read_timeout`` how long the other side may work before it sends something.
        ``counted`` is False when nobody may learn from the public counters that it was sent.
        ``held`` says that the other side may work for minutes before it answers, so the request
        takes a connection of the streams, and leaves the few others for everybody else.
        Raises :class:`FederationUnreachableError`, also for a redirect or an
        answer above ``max_response_bytes``.
        """
        request = await self._signed(origin, method, target, subject, body, headers, read_timeout)
        client = self._listener if held else self._client
        with self._reported(origin, counted=counted):
            async with asyncio.timeout(timeout):
                response = await client.send(request, stream=True)
                try:
                    content = b"".join(
                        [chunk async for chunk in _limited(response, max_response_bytes)]
                    )
                finally:
                    await response.aclose()
        if counted:
            OUTBOUND_REQUESTS.labels(outcome="ok").inc()
        return FederationResponse(response.status_code, response.headers, content)

    async def open_stream(
        self,
        origin: InstanceOrigin,
        target: str,
        *,
        max_response_bytes: int,
        subject: Subject | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = 60.0,
    ) -> FederationStream:
        """Start to read a file without ever holding more than a part of it.

        Fails like :meth:`request`. The caller closes the result, whatever happens.
        """
        request = await self._signed(origin, "GET", target, subject, b"", headers, timeout)
        started = time.monotonic()
        with self._reported(origin):
            async with asyncio.timeout(timeout):
                response = await self._client.send(request, stream=True)
        OUTBOUND_REQUESTS.labels(outcome="ok").inc()
        left = timeout - (time.monotonic() - started)
        return FederationStream(response, max_response_bytes, left, lambda: self._reported(origin))

    async def open_events(
        self,
        origin: InstanceOrigin,
        target: str,
        *,
        max_response_bytes: int,
        subject: Subject | None = None,
        silence: float,
        headers: Mapping[str, str] | None = None,
        method: str = "GET",
        body: bytes = b"",
    ) -> FederationStream:
        """Start to listen to an event stream, which lasts until one of the two ends it.

        ``silence`` is how long the other side may send nothing. Fails like :meth:`request`,
        and the caller closes the result, whatever happens.
        """
        request = await self._signed(origin, method, target, subject, body, headers, silence)
        with self._reported(origin):
            async with asyncio.timeout(silence):
                response = await self._listener.send(request, stream=True)
        OUTBOUND_REQUESTS.labels(outcome="ok").inc()
        return FederationStream(
            response, max_response_bytes, silence, lambda: self._reported(origin), lasting=True
        )

    async def fetch_discovery(
        self, origin: InstanceOrigin, *, counted: bool = True
    ) -> DiscoveryDocument:
        """Fetch and validate an instance's discovery document.

        ``counted`` is that of :meth:`request`. Raises :class:`FederationUnreachableError` or
        :class:`InvalidDiscoveryDocumentError`. It applies no limit on how often it
        fetches; :class:`RemoteKeySource` does.
        """
        response = await self.request(
            origin,
            "GET",
            DISCOVERY_PATH,
            max_response_bytes=MAX_DISCOVERY_BYTES,
            headers={"Accept": "application/json"},
            timeout=10.0,
            counted=counted,
        )
        if response.status != 200:
            raise FederationUnreachableError
        return parse_discovery_document(response.body, fetched_from=origin)

    async def aclose(self) -> None:
        """Close connections and stop resolving names."""
        await self._client.aclose()
        await self._listener.aclose()
        self._resolver.shutdown(wait=False, cancel_futures=True)


class FederationStream:
    """An answer whose body is read while it is passed on, within its size limit.

    May be read and closed by another task than the one that opened it.
    """

    def __init__(
        self,
        response: httpx.Response,
        limit: int,
        patience: float,
        reported: Callable[[], AbstractContextManager[None]],
        *,
        lasting: bool = False,
    ) -> None:
        """``patience`` is how long the other instance may let this one wait altogether.

        The time that a slow reader here takes does not count. For a ``lasting`` answer it
        is how long each single part may take.
        """
        self.status = response.status_code
        self.headers = response.headers
        self._response = response
        # A chunk size makes httpx wait until that much is there, and an event is small.
        self._parts = _limited(response, limit, None if lasting else _CHUNK_BYTES)
        self._patience = patience
        self._lasting = lasting
        self._reported = reported

    async def read(self) -> bytes:
        """Return the next part, or nothing at the end.

        Raises :class:`FederationUnreachableError`; what was read until then is not the file.
        """
        started = time.monotonic()
        with self._reported():
            async with asyncio.timeout(max(self._patience, 0)):
                part = await anext(self._parts, b"")
        if not self._lasting:
            self._patience -= time.monotonic() - started
        return part

    async def aclose(self) -> None:
        """Give the connection back."""
        await self._response.aclose()


async def _limited(
    response: httpx.Response, limit: int, chunk_bytes: int | None = _CHUNK_BYTES
) -> AsyncIterator[bytes]:
    """Yield the body as it was sent, and refuse one that is not what was asked for."""
    if 300 <= response.status_code < 400:
        raise _UnacceptableResponseError("redirect")
    # Sizes are counted on the wire, so nothing may expand afterwards.
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise _UnacceptableResponseError("content_encoding")
    declared = response.headers.get("Content-Length")
    if declared is not None and int(declared) > limit:
        raise _UnacceptableResponseError("response_too_large")
    received = waiting = 0
    held: list[bytes] = []
    async for part in response.aiter_raw():
        if received + len(part) > limit:
            # A reader who passes it on, such as a browser with a picture, gets all that is allowed.
            if within := b"".join([*held, part[: limit - received]]):
                yield within
            raise _UnacceptableResponseError("response_too_large")
        received += len(part)
        held.append(part)
        waiting += len(part)
        if chunk_bytes is None or waiting >= chunk_bytes:
            yield b"".join(held)
            held, waiting = [], 0
    if held:
        yield b"".join(held)


# A refused destination is a connection error as well.
_NEVER_CONNECTED = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


def _failure_reason(exc: Exception) -> str:
    """Name a failure for logs and metrics."""
    if isinstance(exc, _UnacceptableResponseError):
        return exc.reason
    if isinstance(exc, DestinationRefusedError):
        return "destination_refused"
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "timeout"
    if isinstance(exc, httpx.ConnectError):
        return "connect_failed"
    return "protocol_error"
