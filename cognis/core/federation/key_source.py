"""Keys of other instances: discovery fetches, their limits and the cache.

A token is unverified when its key is looked up, so anyone can make this module
want to contact any host. Every table here is bounded, and an entry whose limit is
still in force is never evicted: under a flood new origins are refused instead of
limits being forgotten.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from ipaddress import IPv4Address, IPv6Network, ip_address
from typing import Protocol

from prometheus_client import Counter

from cognis.core.federation.discovery import (
    DISCOVERY_LIFETIME_SECONDS,
    DiscoveryDocument,
    InvalidDiscoveryDocumentError,
)
from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.tokens import Clock, IssuerKey, KeyUnavailableError, RefusalReason
from cognis.core.federation.transport import FederationUnreachableError
from cognis.logging import get_logger

logger = get_logger(__name__)

DISCOVERY_FETCHES = Counter(
    "cognis_federation_discovery_fetches_total",
    "Discovery documents fetched from other instances by outcome",
    ["outcome"],
)

# Fetch and validate one origin's document. Expected failures are
# ``FederationUnreachableError`` and ``InvalidDiscoveryDocumentError``.
DiscoveryFetcher = Callable[[InstanceOrigin], Awaitable[DiscoveryDocument]]


@dataclass(frozen=True, slots=True)
class DiscoveryRecord:
    """A discovery document and when it was fetched.

    ``fetched_at`` is Unix time in whole seconds, so that any store returns exactly
    the value it was given.
    """

    document: DiscoveryDocument
    fetched_at: int


class DiscoveryStore(Protocol):
    """Durable home of the documents of instances that proved their identity."""

    async def load(self, origin: InstanceOrigin) -> DiscoveryRecord | None:
        """Return the stored record, however old. Called for unverified origins."""
        ...

    async def replace(self, stored: DiscoveryRecord | None, record: DiscoveryRecord) -> None:
        """Store the record if the origin still has ``stored``, or still has none.

        Compare ``fetched_at`` for equality in one atomic write, and do nothing when
        another request was faster. Dates never decide which record is newer, because
        a corrected clock would then protect an outdated key. Called only after a
        request signed with a key of ``record`` was verified.
        """
        ...


class InMemoryDiscoveryStore:
    """Process-local store that forgets the least recently used instances."""

    def __init__(self, max_records: int = 1024) -> None:
        self._max_records = max_records
        self._records: OrderedDict[InstanceOrigin, DiscoveryRecord] = OrderedDict()

    async def load(self, origin: InstanceOrigin) -> DiscoveryRecord | None:
        """Return the stored record, however old."""
        record = self._records.get(origin)
        if record is not None:
            self._records.move_to_end(origin)
        return record

    async def replace(self, stored: DiscoveryRecord | None, record: DiscoveryRecord) -> None:
        """Store the record if the origin still has ``stored``, or still has none."""
        origin = record.document.origin
        current = self._records.get(origin)
        if _date(current) != _date(stored):
            return
        self._records[origin] = record
        self._records.move_to_end(origin)
        if len(self._records) > self._max_records:
            self._records.popitem(last=False)


def _date(record: DiscoveryRecord | None) -> int | None:
    return None if record is None else record.fetched_at


@dataclass(frozen=True, slots=True)
class FetchLimits:
    """Bounds of discovery fetches. Times are in seconds."""

    document_lifetime: float = DISCOVERY_LIFETIME_SECONDS
    # How far ahead the clock of the replica that stored a document may be.
    clock_skew: float = 60
    origin_interval: float = 60
    failure_lifetime: float = 600
    client_fetches: int = 10
    client_window: float = 60
    # Known instances and first contacts each get this many slots and entries, so
    # a flood of invented origins cannot stop instances that already federate.
    concurrent_fetches: int = 16
    tracked_origins: int = 8192
    tracked_clients: int = 8192
    # Documents kept in this process, most of them from unproven instances.
    recent_documents: int = 512


@dataclass(slots=True)
class _Fetched:
    """A document that this process fetched itself.

    Its age comes from the monotonic clock: the wall clock may have been corrected since.
    """

    record: DiscoveryRecord
    fetched_at: float
    # The stored record that is known not to be newer. Any other one came later.
    newer_than: DiscoveryRecord | None


class RemoteKeySource:
    """Resolves keys of other instances for :class:`RequestVerifier`."""

    def __init__(
        self,
        *,
        fetch: DiscoveryFetcher,
        store: DiscoveryStore,
        limits: FetchLimits | None = None,
        counted: bool = True,
        clock: Clock = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """``clock`` dates documents for the store; ``monotonic`` measures everything else.

        ``counted`` is False when the public counters must not tell of its fetches.
        """
        self._fetch = fetch
        self._store = store
        self._counted = counted
        self._limits = limits or FetchLimits()
        self._clock = clock
        self._monotonic = monotonic
        self._known = _FetchLane(self._limits)
        self._first_contacts = _FetchLane(self._limits)
        self._clients = _ClientBudgets(self._limits)
        self._recent: OrderedDict[InstanceOrigin, _Fetched] = OrderedDict()
        self._fetching: dict[InstanceOrigin, asyncio.Task[DiscoveryRecord | None]] = {}

    async def resolve(self, origin: InstanceOrigin, kid: str, *, client_ip: str) -> IssuerKey:
        """Return the origin's own key, or raise :class:`KeyUnavailableError`."""
        stored = await self._store.load(origin)
        # No await from here to the task creation in ``_refresh``: concurrent
        # requests must all see the same cache, limits and running fetch.
        record = self._newest_fresh(origin, stored)
        key = record.document.verification_key(kid) if record else None
        if record is None or key is None:
            lane = self._first_contacts if stored is None else self._known
            record = await self._refresh(origin, stored, lane, client_ip)
            key = record.document.verification_key(kid)
            if key is None:
                raise KeyUnavailableError(RefusalReason.UNKNOWN_KEY)

        return IssuerKey(key, partial(self._confirm, stored, record))

    async def is_instance(self, origin: InstanceOrigin, *, client_ip: str) -> bool:
        """Whether a Cognis instance answers at the origin, as far as the limits let us ask.

        For a decision that a person here takes about an instance that proved nothing yet.
        """
        stored = await self._store.load(origin)
        if self._newest_fresh(origin, stored) is not None:
            return True
        lane = self._first_contacts if stored is None else self._known
        try:
            await self._refresh(origin, stored, lane, client_ip)
        except KeyUnavailableError:
            return False
        return True

    async def _confirm(self, stored: DiscoveryRecord | None, record: DiscoveryRecord) -> None:
        """Store exactly the record that proved the instance."""
        # Two controllers can give different documents the same date.
        if stored != record:
            await self._store.replace(stored, record)
            # This process fetched the record, and holds only its latest one. So that one is
            # not older, although the store got this one after it.
            recent = self._recent.get(record.document.origin)
            if recent is not None:
                recent.newer_than = record

    async def aclose(self) -> None:
        """Cancel running fetches."""
        tasks = list(self._fetching.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _newest_fresh(
        self, origin: InstanceOrigin, stored: DiscoveryRecord | None
    ) -> DiscoveryRecord | None:
        """Return the newest usable record.

        Only the newest one counts, so a key the instance removed stops working as
        soon as a newer document is seen. A stored date in the future means that a clock
        was set back, not that the document is fresh.

        Dates do not say whether the stored or the fetched document is newer, because the
        clock of either controller may have been wrong. What reached the store after this
        process fetched its document counts as newer.
        """
        limits, recent = self._limits, self._recent.get(origin)
        if stored is not None and not (
            -limits.clock_skew <= self._clock() - stored.fetched_at < limits.document_lifetime
        ):
            stored = None
        if recent is not None and stored is not None and stored != recent.newer_than:
            # For good: a corrected clock can make the stored one unusable later.
            del self._recent[origin]
            return stored
        if recent is None or self._monotonic() - recent.fetched_at >= limits.document_lifetime:
            return stored
        return recent.record

    async def _refresh(
        self,
        origin: InstanceOrigin,
        stored: DiscoveryRecord | None,
        lane: _FetchLane,
        client_ip: str,
    ) -> DiscoveryRecord:
        task = self._fetching.get(origin)
        if task is None:
            now = self._monotonic()
            # An origin changes lanes when it proves itself; its limits go with it.
            for either in (self._known, self._first_contacts):
                either.check_origin(origin, now)
            lane.check_capacity(now)
            # Last, so only a request that causes a fetch pays for it.
            self._clients.charge(client_ip, now)
            lane.start(origin, now)
            task = asyncio.create_task(self._fetch_record(origin, stored, lane))
            self._fetching[origin] = task
        # The fetch belongs to every waiting request, so one that goes away must
        # not cancel it.
        record = await asyncio.shield(task)
        if record is None:
            raise KeyUnavailableError(RefusalReason.DISCOVERY_FAILED)
        return record

    async def _fetch_record(
        self, origin: InstanceOrigin, newer_than: DiscoveryRecord | None, lane: _FetchLane
    ) -> DiscoveryRecord | None:
        fetched_at, started = int(self._clock()), self._monotonic()
        failure = None
        try:
            document = await self._fetch(origin)
        except FederationUnreachableError:
            failure = "unreachable"
        except InvalidDiscoveryDocumentError:
            failure = "invalid_document"
        finally:
            lane.finish()
            del self._fetching[origin]
        if self._counted:
            DISCOVERY_FETCHES.labels(outcome=failure or "ok").inc()
        if failure is not None:
            lane.fail(origin, self._monotonic())
            logger.info(
                "Could not use another instance's discovery document",
                extra={"extra_data": {"instance": origin, "reason": failure}},
            )
            return None
        record = DiscoveryRecord(document, fetched_at)
        self._recent[origin] = _Fetched(record, started, newer_than)
        self._recent.move_to_end(origin)
        if len(self._recent) > self._limits.recent_documents:
            self._recent.popitem(last=False)
        return record


class _FetchLane:
    """Interval, failure and concurrency limits for one group of origins."""

    def __init__(self, limits: FetchLimits) -> None:
        self._limits = limits
        self._running = 0
        # When the origin may be fetched again, and why not before.
        self._blocked: dict[InstanceOrigin, tuple[float, RefusalReason]] = {}
        # No entry ends before this time, so a full table is scanned only then.
        self._next_end = 0.0

    def check_origin(self, origin: InstanceOrigin, now: float) -> None:
        """Raise :class:`KeyUnavailableError` when the origin must not be fetched now."""
        until, reason = self._blocked.get(origin, (now, RefusalReason.FETCH_INTERVAL))
        if now < until:
            raise KeyUnavailableError(reason)

    def check_capacity(self, now: float) -> None:
        """Raise :class:`KeyUnavailableError` when the lane cannot take one more fetch."""
        if self._running >= self._limits.concurrent_fetches:
            raise KeyUnavailableError(RefusalReason.FETCH_CAPACITY)
        if len(self._blocked) < self._limits.tracked_origins:
            return
        if now >= self._next_end:
            self._blocked = {key: entry for key, entry in self._blocked.items() if now < entry[0]}
            self._next_end = min((until for until, _ in self._blocked.values()), default=now)
        if len(self._blocked) >= self._limits.tracked_origins:
            raise KeyUnavailableError(RefusalReason.FETCH_CAPACITY)

    def start(self, origin: InstanceOrigin, now: float) -> None:
        """Take a slot and start the origin's interval."""
        self._running += 1
        until = now + self._limits.origin_interval
        self._blocked[origin] = (until, RefusalReason.FETCH_INTERVAL)
        self._next_end = min(self._next_end, until)

    def finish(self) -> None:
        """Give the slot back."""
        self._running -= 1

    def fail(self, origin: InstanceOrigin, now: float) -> None:
        """Remember that the origin has no usable document."""
        self._blocked[origin] = (
            now + self._limits.failure_lifetime,
            RefusalReason.DISCOVERY_RECENTLY_FAILED,
        )


class _ClientBudgets:
    """How many fetches each client network may cause in a sliding window."""

    def __init__(self, limits: FetchLimits) -> None:
        self._limits = limits
        # Ordered by latest fetch, so only the first entry can be the oldest.
        self._fetches: OrderedDict[str, deque[float]] = OrderedDict()

    def charge(self, client_ip: str, now: float) -> None:
        """Count one fetch, or raise :class:`KeyUnavailableError`."""
        client = client_network(client_ip)
        window_start = now - self._limits.client_window
        while self._fetches:
            oldest, times = next(iter(self._fetches.items()))
            if times[-1] > window_start:
                break
            del self._fetches[oldest]
        times = self._fetches.get(client, deque())
        while times and times[0] <= window_start:
            times.popleft()
        if len(times) >= self._limits.client_fetches or (
            client not in self._fetches and len(self._fetches) >= self._limits.tracked_clients
        ):
            raise KeyUnavailableError(RefusalReason.CLIENT_FETCH_BUDGET)
        times.append(now)
        self._fetches[client] = times
        self._fetches.move_to_end(client)


def client_network(client_ip: str) -> str:
    """Return the budget's owner: an IPv4 address or an IPv6 /64.

    One IPv6 host usually controls a whole /64, so its addresses share a budget.
    """
    try:
        address = ip_address(client_ip)
    except ValueError:
        return "unknown"
    if isinstance(address, IPv4Address):
        return str(address)
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return str(IPv6Network((int(address), 64), strict=False))
