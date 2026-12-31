from __future__ import annotations

import asyncio
import gc
import weakref
from collections import Counter
from collections.abc import AsyncIterator
from typing import Any

import pytest

from cognis.core.federation.discovery import (
    DiscoveryDocument,
    InvalidDiscoveryDocumentError,
    build_discovery_document,
)
from cognis.core.federation.identity import InstanceOrigin, canonicalize_origin
from cognis.core.federation.key_source import (
    DiscoveryRecord,
    FetchLimits,
    InMemoryDiscoveryStore,
    RemoteKeySource,
)
from cognis.core.federation.keys import FederationKeySet
from cognis.core.federation.tokens import KeyUnavailableError
from cognis.core.federation.transport import FederationUnreachableError

A = canonicalize_origin("https://a.example.org")
OLD_KEYS = FederationKeySet.generate()
NEW_KEYS = FederationKeySet.generate()
CLIENT = "203.0.113.9"


def origin(number: int) -> InstanceOrigin:
    return canonicalize_origin(f"https://attacker-{number}.example.org")


def client(number: int) -> str:
    return f"198.18.{number // 250}.{number % 250}"


class World:
    """Other instances, a store that records writes, and the time."""

    def __init__(self, limits: FetchLimits | None = None) -> None:
        self.now = 1_800_000_000.0
        # How wrong the wall clock is. The monotonic clock does not know.
        self.ahead = 0.0
        self.fetches: Counter[InstanceOrigin] = Counter()
        self.keys: dict[InstanceOrigin, FederationKeySet] = {}
        self.failures: dict[InstanceOrigin, Exception] = {}
        self.gate: asyncio.Event | None = None
        self.running = 0
        self.most_running = 0
        self.documents: list[weakref.ref[DiscoveryDocument]] = []
        self.saved: list[DiscoveryRecord] = []
        self.memory = InMemoryDiscoveryStore()
        self.source = RemoteKeySource(
            fetch=self.fetch,
            store=self,
            limits=limits,
            clock=lambda: self.now + self.ahead,
            monotonic=lambda: self.now - 1_700_000_000,
        )

    async def load(self, wanted: InstanceOrigin) -> DiscoveryRecord | None:
        return await self.memory.load(wanted)

    async def replace(self, stored: DiscoveryRecord | None, record: DiscoveryRecord) -> None:
        self.saved.append(record)
        await self.memory.replace(stored, record)

    async def fetch(self, wanted: InstanceOrigin) -> DiscoveryDocument:
        self.fetches[wanted] += 1
        self.running += 1
        self.most_running = max(self.most_running, self.running)
        try:
            await (self.gate.wait() if self.gate else asyncio.sleep(0))
            if wanted in self.failures:
                raise self.failures[wanted]
            document = build_discovery_document(
                origin=wanted, key_set=self.keys.get(wanted, OLD_KEYS), software_version="1"
            )
            self.documents.append(weakref.ref(document))
            return document
        finally:
            self.running -= 1

    async def resolve(
        self, wanted: InstanceOrigin, kid: str = OLD_KEYS.active_kid, client_ip: str = CLIENT
    ) -> Any:
        return (await self.source.resolve(wanted, kid, client_ip=client_ip)).public_key

    async def refusal(self, *args: Any, **kwargs: Any) -> str:
        with pytest.raises(KeyUnavailableError) as caught:
            await self.resolve(*args, **kwargs)
        return caught.value.reason.value

    async def prove(self, wanted: InstanceOrigin, kid: str = OLD_KEYS.active_kid) -> None:
        """Verify a request signed by the instance."""
        key = await self.source.resolve(wanted, kid, client_ip="198.51.100.200")
        await key.confirm()

    async def meet(self, wanted: InstanceOrigin) -> None:
        """Let an instance prove itself, a while ago."""
        await self.prove(wanted)
        self.now += 60


@pytest.fixture
async def world() -> AsyncIterator[World]:
    world = World()
    yield world
    await world.source.aclose()


async def test_document_is_fetched_once_an_hour(world: World) -> None:
    expected = OLD_KEYS.active_private_key.public_key()
    assert await world.resolve(A) == expected
    world.now += 3599
    assert await world.resolve(A) == expected
    assert world.fetches[A] == 1
    world.now += 1
    assert await world.resolve(A) == expected
    assert world.fetches[A] == 2


async def test_concurrent_requests_share_one_fetch(world: World) -> None:
    world.gate = asyncio.Event()
    requests = [asyncio.create_task(world.resolve(A, client_ip=client(n))) for n in range(200)]
    await asyncio.sleep(0.01)
    world.gate.set()
    keys = await asyncio.gather(*requests)
    assert keys == [OLD_KEYS.active_private_key.public_key()] * 200
    assert world.fetches[A] == 1


async def test_requester_that_goes_away_does_not_cancel_the_shared_fetch(world: World) -> None:
    world.gate = asyncio.Event()
    first = asyncio.create_task(world.resolve(A))
    second = asyncio.create_task(world.resolve(A))
    await asyncio.sleep(0.01)
    first.cancel()
    await asyncio.sleep(0)
    world.gate.set()
    assert await second == OLD_KEYS.active_private_key.public_key()
    assert first.cancelled()
    assert world.fetches[A] == 1


async def test_unknown_key_refetches_at_most_once_a_minute(world: World) -> None:
    assert await world.refusal(A, "forged") == "unknown_key"
    for second in range(60):
        assert await world.refusal(A, f"forged-{second}", client(second)) == "fetch_interval"
        world.now += 0.99
    assert world.fetches[A] == 1
    world.now += 1
    assert await world.refusal(A, "forged") == "unknown_key"
    assert world.fetches[A] == 2


async def test_rotated_key_is_found_and_the_removed_key_stops_working(world: World) -> None:
    await world.meet(A)
    world.keys[A] = NEW_KEYS
    assert await world.resolve(A, NEW_KEYS.active_kid) == NEW_KEYS.active_private_key.public_key()
    assert await world.refusal(A, OLD_KEYS.active_kid) == "fetch_interval"


async def test_proving_itself_does_not_reset_an_origins_interval(world: World) -> None:
    await world.prove(A)
    assert await world.refusal(A, "forged") == "fetch_interval"
    assert world.fetches[A] == 1


@pytest.mark.parametrize(
    "failure", [FederationUnreachableError(), InvalidDiscoveryDocumentError("broken")]
)
async def test_failed_discovery_is_not_repeated_for_ten_minutes(
    world: World, failure: Exception
) -> None:
    world.failures[A] = failure
    assert await world.refusal(A) == "discovery_failed"
    del world.failures[A]
    world.now += 599
    assert await world.refusal(A) == "discovery_recently_failed"
    assert world.fetches[A] == 1
    world.now += 1
    await world.resolve(A)
    assert world.fetches[A] == 2


async def test_forged_key_ids_cannot_disable_a_cached_instance(world: World) -> None:
    await world.meet(A)
    world.failures[A] = FederationUnreachableError()
    assert await world.refusal(A, "forged") == "discovery_failed"
    assert await world.resolve(A) == OLD_KEYS.active_private_key.public_key()


async def test_unexpected_errors_are_visible_and_still_limited(world: World) -> None:
    world.failures[A] = RuntimeError("bug")
    with pytest.raises(RuntimeError, match="bug"):
        await world.resolve(A)
    assert await world.refusal(A) == "fetch_interval"
    assert world.fetches[A] == 1


# --- What reaches the store ---


async def test_only_a_proven_instance_is_stored(world: World) -> None:
    await world.resolve(A)
    assert world.saved == []
    # The document waits here, so a forged first request cannot lock the real one out.
    await world.resolve(A)
    assert world.fetches[A] == 1

    for _ in range(3):
        await world.prove(A)
    assert [record.document.origin for record in world.saved] == [A]
    assert world.saved[0].fetched_at == world.now

    world.now += 3600
    await world.prove(A)
    assert [record.fetched_at for record in world.saved] == [world.now - 3600, world.now]


async def test_only_the_document_that_proved_the_instance_is_stored(world: World) -> None:
    slow = await world.source.resolve(A, OLD_KEYS.active_kid, client_ip=CLIENT)
    # While that request sends its body, a forged key ID makes A's next document appear.
    world.now += 60
    world.keys[A] = NEW_KEYS
    assert await world.refusal(A, "forged") == "unknown_key"
    await slow.confirm()
    stored = await world.memory.load(A)
    assert stored is not None and stored.fetched_at == world.now - 60

    await world.prove(A, NEW_KEYS.active_kid)
    await slow.confirm()
    stored = await world.memory.load(A)
    assert stored is not None and stored.fetched_at == world.now


async def test_failed_store_write_is_visible_and_repeated(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:

        async def broken(stored: DiscoveryRecord | None, record: DiscoveryRecord) -> None:
            raise ConnectionError("database is down")

        patch.setattr(world.memory, "replace", broken)
        with pytest.raises(ConnectionError):
            await world.prove(A)
    await world.prove(A)
    assert await world.memory.load(A) is not None


async def test_stored_documents_survive_a_restart(world: World) -> None:
    await world.meet(A)
    restarted = World()
    restarted.memory = world.memory
    restarted.now = world.now
    await restarted.resolve(A)
    assert not restarted.fetches


async def test_slow_store_read_does_not_miss_a_finished_fetch(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = asyncio.Event()

    async def slow_miss(wanted: InstanceOrigin) -> None:
        await release.wait()

    with monkeypatch.context() as patch:
        patch.setattr(world.memory, "load", slow_miss)
        late = asyncio.create_task(world.resolve(A))
        await asyncio.sleep(0)
    await world.prove(A)
    release.set()
    assert await late == OLD_KEYS.active_private_key.public_key()
    assert world.fetches[A] == 1


async def test_setting_the_clock_back_does_not_revive_a_removed_key(world: World) -> None:
    await world.meet(A)
    corrected = World()
    corrected.memory = world.memory
    corrected.keys[A] = NEW_KEYS
    corrected.now = world.now - 7200
    for _ in range(3):
        await corrected.prove(A, NEW_KEYS.active_kid)
    assert corrected.fetches[A] == 1

    # The replaced document is gone, also when its old date would look fresh again.
    restarted = World()
    restarted.memory = world.memory
    restarted.keys[A] = NEW_KEYS
    restarted.now = world.now
    assert await restarted.refusal(A) == "unknown_key"


async def test_a_corrected_clock_does_not_make_a_document_last_longer(world: World) -> None:
    world.ahead = 7200
    await world.resolve(A)
    world.ahead = 0
    world.now += 3599
    await world.resolve(A)
    assert world.fetches[A] == 1
    world.now += 1
    world.keys[A] = NEW_KEYS
    assert await world.refusal(A) == "unknown_key"


@pytest.mark.parametrize("ahead", [30, 1800])
async def test_what_another_replica_stored_later_replaces_the_own_document(ahead: int) -> None:
    """Both controllers fetched. The clock of the one with the older document is ahead."""
    first, second = World(), World()
    second.memory = first.memory
    first.ahead = ahead
    await first.resolve(A)
    second.keys[A] = NEW_KEYS
    first.now = second.now = first.now + 10
    await second.prove(A, NEW_KEYS.active_kid)
    assert await first.refusal(A) == "fetch_interval"
    assert await first.resolve(A, NEW_KEYS.active_kid)
    assert first.fetches[A] == 1


async def test_a_document_that_was_replaced_stays_so_when_the_clock_is_corrected() -> None:
    first, second = World(), World()
    second.memory = first.memory
    await first.resolve(A)
    second.keys[A] = first.keys[A] = NEW_KEYS
    second.ahead = 50
    await second.prove(A, NEW_KEYS.active_kid)
    assert await first.resolve(A, NEW_KEYS.active_kid)
    # Now what the other one stored is from the future.
    first.ahead = -30
    first.now += 60
    assert await first.refusal(A) == "unknown_key"


async def test_documents_with_the_same_date_are_not_taken_for_the_same_one() -> None:
    first, second, third = World(), World(), World()
    second.memory = third.memory = first.memory
    first.ahead = 200
    await first.prove(A)
    second.now = third.now = second.now + 200
    second.keys[A] = NEW_KEYS
    await second.prove(A, NEW_KEYS.active_kid)
    assert first.saved[0].fetched_at == second.saved[0].fetched_at
    assert await third.resolve(A, NEW_KEYS.active_kid)
    assert await first.resolve(A, NEW_KEYS.active_kid)
    assert (first.fetches[A], third.fetches[A]) == (1, 0)


async def test_controllers_with_different_clocks_do_not_take_the_document_from_each_other() -> None:
    """Neither can use what the other stored, so each goes on with its own for an hour."""
    first, second = World(), World()
    second.memory = first.memory
    first.ahead = 7200
    for _ in range(59):
        await first.prove(A)
        await second.prove(A)
        first.now += 60
        second.now += 60
    assert (first.fetches[A], second.fetches[A]) == (1, 1)


@pytest.mark.parametrize(("behind", "fetches"), [(60, 0), (61, 1)])
async def test_replicas_with_slightly_different_clocks_share_a_document(
    world: World, behind: int, fetches: int
) -> None:
    await world.prove(A)
    replica = World()
    replica.memory = world.memory
    replica.now = world.now - behind
    await replica.resolve(A)
    assert replica.fetches[A] == fetches


# --- Limits under attack ---


async def test_client_budget_counts_only_fetches_it_caused(world: World) -> None:
    for number in range(10):
        await world.resolve(origin(number))
    for number in range(10):
        await world.resolve(origin(number))
        assert await world.refusal(origin(number), "forged") == "fetch_interval"
    assert await world.refusal(A) == "client_fetch_budget"
    assert world.fetches[A] == 0
    await world.resolve(A, client_ip="203.0.113.10")

    world.now += 60
    await world.resolve(origin(100))


async def test_concurrent_requests_share_the_client_budget(world: World) -> None:
    world.gate = asyncio.Event()
    requests = [asyncio.create_task(world.resolve(origin(n))) for n in range(16)]
    await asyncio.sleep(0.01)
    world.gate.set()
    results = await asyncio.gather(*requests, return_exceptions=True)
    assert sum(isinstance(result, KeyUnavailableError) for result in results) == 6
    assert sum(world.fetches.values()) == 10


@pytest.mark.parametrize(
    "addresses",
    [
        [f"2001:db8:1:2::{number:x}" for number in range(1, 12)],
        [f"2001:db8:1:2:{number:x}::1" for number in range(1, 12)],
        ["203.0.113.9", "::ffff:203.0.113.9"] * 6,
        ["", "testclient", "unix:"] * 4,
    ],
)
async def test_one_client_cannot_multiply_its_budget(world: World, addresses: list[str]) -> None:
    for number, address in enumerate(addresses[:10]):
        await world.resolve(origin(number), client_ip=address)
    assert await world.refusal(A, client_ip=addresses[10]) == "client_fetch_budget"
    await world.resolve(A, client_ip="2001:db8:1:3::1")


async def test_fetches_run_up_to_the_global_cap_and_known_instances_keep_working(
    world: World,
) -> None:
    await world.meet(A)
    world.gate = asyncio.Event()
    flood = [asyncio.create_task(world.resolve(origin(n), client_ip=client(n))) for n in range(500)]
    await asyncio.sleep(0.05)
    assert world.running == 16
    known = asyncio.create_task(world.resolve(A, "forged"))
    await asyncio.sleep(0.01)
    assert world.running == 17
    world.gate.set()
    results = await asyncio.gather(*flood, return_exceptions=True)
    refused = [r for r in results if isinstance(r, KeyUnavailableError)]
    assert {error.reason.value for error in refused} == {"fetch_capacity"}
    assert len(refused) == 484
    with pytest.raises(KeyUnavailableError):
        await known
    assert world.most_running == 17

    # Refused origins were not fetched, so nothing about them is remembered.
    world.gate = None
    await world.resolve(origin(499), client_ip=client(499))


async def test_flood_of_origins_neither_resets_limits_nor_grows_memory() -> None:
    world = World(FetchLimits(tracked_origins=200, tracked_clients=100_000, recent_documents=20))
    await world.meet(origin(9000))
    failing = origin(9001)
    world.failures[failing] = FederationUnreachableError()
    await world.refusal(failing)
    await world.refusal(A, "forged")

    outcomes: Counter[str] = Counter()
    for number in range(2000):
        try:
            await world.resolve(origin(number), client_ip=client(number))
            outcomes["fetched"] += 1
        except KeyUnavailableError as exc:
            outcomes[exc.reason.value] += 1
    # Two entries were taken before the flood.
    assert outcomes == {"fetched": 198, "fetch_capacity": 1802}
    assert await world.refusal(A, "forged", client(3000)) == "fetch_interval"
    assert await world.refusal(failing, client_ip=client(3001)) == "discovery_recently_failed"
    assert (world.fetches[A], world.fetches[failing]) == (1, 1)

    gc.collect()
    assert sum(reference() is not None for reference in world.documents) <= 21

    # A known instance refreshes during the flood, and the table frees itself.
    world.keys[origin(9000)] = NEW_KEYS
    await world.resolve(origin(9000), NEW_KEYS.active_kid, client(3002))
    world.now += 60
    await world.resolve(origin(5000), client_ip=client(3003))


async def test_a_full_table_frees_each_entry_when_it_ends() -> None:
    world = World(FetchLimits(tracked_origins=2))
    world.failures[A] = FederationUnreachableError()
    await world.refusal(A)
    # The failure stays for ten minutes; the other entry is reused every minute.
    for number in range(3):
        await world.resolve(origin(number))
        assert await world.refusal(origin(99)) == "fetch_capacity"
        world.now += 60


async def test_flood_of_clients_is_bounded() -> None:
    world = World(FetchLimits(tracked_clients=50))
    results = Counter[str]()
    for number in range(500):
        try:
            await world.resolve(origin(number), client_ip=client(number))
            results["fetched"] += 1
        except KeyUnavailableError as exc:
            results[exc.reason.value] += 1
    assert results == {"fetched": 50, "client_fetch_budget": 450}
    world.now += 60
    await world.resolve(A, client_ip=client(501))


async def test_in_memory_store_keeps_the_most_recently_used_instances() -> None:
    store = InMemoryDiscoveryStore(max_records=2)
    for number in (1, 2):
        await store.replace(None, record(number))
    assert await store.load(origin(1)) is not None
    await store.replace(None, record(3))
    assert await store.load(origin(2)) is None
    assert await store.load(origin(1)) is not None
    assert await store.load(origin(3)) is not None


def record(number: int) -> DiscoveryRecord:
    document = build_discovery_document(
        origin=origin(number), key_set=OLD_KEYS, software_version="1"
    )
    return DiscoveryRecord(document, fetched_at=1)
