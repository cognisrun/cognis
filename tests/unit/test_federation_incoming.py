"""What arrives from people on other instances: receiving, answering, limits and blocks."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import update

from cognis.core.agent_registry import REMOTE_CONTACT_AGENT_ID
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.incoming import MAX_PENDING, MAX_PENDING_PER_INSTANCE
from cognis.store.federation_models import (
    FederatedPrincipalRow,
    FederationInboundItemRow,
    FederationInboundSyncRow,
    FederationInstanceRow,
    FederationOutboxRow,
    FederationUserBlockRow,
)
from cognis.store.models import Conversation, InboxNotificationRow, User
from cognis.store.queries import create_conversation, lock_user
from tests.unit.federation_env import (
    ALICE,
    A,
    B,
    C,
    Clock,
    Cluster,
    Network,
    add_person,
    answer,
    config,
    database,
    unreachable,
)
from tests.unit.federation_sharing_env import TABLES, Elsewhere, Side, change, metadata, profile
from tests.unit.test_federation_delivery import eventually, running, settle

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    return Clock(monkeypatch)


@pytest.fixture
async def cluster(
    backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> AsyncIterator[Cluster]:
    async with database(backend, tmp_path, tables=TABLES) as db:
        opened = Cluster(db, config(monkeypatch, tmp_path), Network(), monkeypatch)
        yield opened
        await opened.close()


@pytest.fixture
async def here(cluster: Cluster, tmp_path: Path) -> Side:
    """The instance of alice."""
    side = Side(await cluster.replica(), tmp_path)
    await add_person(side.factory, ALICE, "alice", name="Alice Example")
    return side


@pytest.fixture
def there(cluster: Cluster) -> Elsewhere:
    """The instance of bob, who shares things."""
    return Elsewhere(cluster.network)


async def items(side: Side, email: str = ALICE, **filters: Any) -> list[Any]:
    everything = ("pending", "accepted", "declined", "revoked", "ended")
    return (await side.incoming.list_items(email, **{"statuses": everything, **filters})).items


async def refused(operation: Any) -> tuple[int, str]:
    with pytest.raises(FederationSharingError) as caught:
        await operation
    return caught.value.status, caught.value.code


async def receive(side: Side, *arguments: Any, **options: Any) -> str | None:
    return await side.deliver(await change(side, *arguments, **options))


# --- Receiving ---


@both_databases
async def test_a_share_arrives_waits_and_is_accepted(here: Side, there: Elsewhere) -> None:
    there.resources["g-1"] = metadata(
        title="Trip\u202e <b>plan</b>\u2028", owner_name="Bob\u0007 Ex"
    )
    there.profiles["bob"] = profile()
    await there.tell(here, "g-1")
    await settle(here.replica.runtime.intake)
    # Receiving asked for nothing that a person who does not exist would not cause.
    assert there.asked == [("GET resources/grant/g-1", "@alice@here.example.org")]
    [item] = await items(here)
    assert (item.kind, item.title, item.status, item.available) == (
        "document",
        "Trip <b>plan</b>",
        "pending",
        True,
    )
    assert (item.owner.handle, item.owner.display_name, item.owner.instance) == (
        "@bob@a.example.org",
        "Bob Ex",
        "a.example.org",
    )
    [notice] = here.announced
    assert (notice.user_email, notice.kind) == (ALICE, "federation.share.received")
    assert notice.body == (
        "Bob Ex (@bob@a.example.org) shared the document “Trip <b>plan</b>” via a.example.org."
    )
    assert notice.href == "/library?lib_tab=shared"
    assert await here.incoming.resolve(ALICE, item.item_id) is None

    accepted = await here.incoming.accept(ALICE, item.item_id)
    assert (accepted.status, accepted.owner.display_name) == ("accepted", "Bob Example")
    # Now that alice reacted, bob's profile may be read.
    assert there.asked[1:] == [("GET profiles/bob", "instance")]
    assert (await here.incoming.accept(ALICE, item.item_id)).status == "accepted"
    assert len(there.asked) == 2
    reference = await here.incoming.resolve(ALICE, item.item_id)
    assert reference is not None
    assert (reference.origin, reference.remote_id, str(reference.reader)) == (
        A,
        "g-1",
        "@alice@here.example.org",
    )
    async with here.factory() as session:
        alice = await session.get(User, ALICE)
        assert alice is not None and alice.username_locked_at is not None
    for foreign in (
        here.incoming.accept("carol@example.com", item.item_id),
        here.incoming.decline("carol@example.com", item.item_id),
        here.incoming.open("carol@example.com", item.item_id),
        here.incoming.get("carol@example.com", item.item_id),
    ):
        assert await refused(foreign) == (404, "not_found")


@both_databases
async def test_changes_apply_in_order_and_an_end_is_final(here: Side) -> None:
    item_id = await receive(here, "g-1")
    assert item_id is not None
    await receive(here, "g-1", 3, title="Third", capabilities=["act"])
    for late in (1, 2, 3):
        assert await receive(here, "g-1", late, title="Late") == item_id
    [item] = await items(here)
    assert (item.title, item.capabilities) == ("Third", ["act"])
    await here.incoming.accept(ALICE, item_id)
    await receive(here, "g-1", 4, status="revoked", title="", owner_name="", capabilities=[])
    await receive(here, "g-1", 5, title="Back again")
    [item] = await items(here)
    assert (item.status, item.title, item.available) == ("revoked", "Third", False)
    assert await here.incoming.resolve(ALICE, item_id) is None
    assert await refused(here.incoming.accept(ALICE, item_id)) == (409, "item_ended")
    assert (await here.incoming.decline(ALICE, item_id)).status == "revoked"
    assert [notice.kind for notice in here.announced] == [
        "federation.share.received",
        "federation.share.revoked",
    ]
    assert "stopped sharing the document “Third”" in here.announced[1].body
    assert here.announced[1].href == "/library?lib_tab=shared"
    assert await here.replica.count(FederationOutboxRow) == 0

    # Something that ended before it was ever seen, or that this release does not know.
    for number, overrides in enumerate(({"status": "revoked"}, {"kind": "spaceship"})):
        assert await receive(here, f"x-{number}", **overrides) is None
    # A share that was withdrawn before anybody accepted it needs no second notice.
    withdrawn = await receive(here, "g-2")
    await receive(here, "g-2", 2, status="revoked")
    assert (await here.incoming.get(ALICE, str(withdrawn))).status == "revoked"
    assert len(here.announced) == 3


@both_databases
async def test_a_change_of_an_agent_leaves_the_chat_with_it_alone(here: Side) -> None:
    """Chats are listed by their last change, and that is not for the agent's owner to make."""
    agent = {"kind": "agent", "agent_id": "gardener", "capabilities": []}
    item_id = await receive(here, "g-1", title="Travel", **agent)
    assert item_id is not None
    await here.incoming.accept(ALICE, item_id)
    async with here.factory() as session:
        # Which agent stands for the remote one does not matter here.
        chat = await create_conversation(
            session, ALICE, REMOTE_CONTACT_AGENT_ID, "a2a_remote", title="Prague"
        )
        stored = await session.get_one(FederationInboundItemRow, item_id)
        stored.local_conversation_id = chat.conversation_id
        await session.commit()
        await session.refresh(chat)
        before = (chat.title, chat.updated_at, chat.context_data)
    await receive(here, "g-1", 2, title="Trips", **agent)
    [item] = await items(here)
    assert (item.title, item.local_conversation_id) == ("Trips", chat.conversation_id)
    async with here.factory() as session:
        kept = await session.get_one(Conversation, chat.conversation_id)
        assert (kept.title, kept.updated_at, kept.context_data) == before


@both_databases
@pytest.mark.parametrize("trust", ["trusted", "allowlist"])
async def test_items_of_trusted_instances_need_no_acceptance(
    here: Side, there: Elsewhere, trust: str
) -> None:
    waiting = await receive(here, "early")
    await here.replica.set("trusted_instances", [A])
    if trust == "allowlist":
        await here.replica.set("mode", "allowlist")
    item_id = await receive(here, "g-1")
    assert (await here.incoming.get(ALICE, str(item_id))).status == "accepted"
    # Trusting an instance later accepts nothing that already waited.
    assert (await here.incoming.get(ALICE, str(waiting))).status == "pending"
    assert await here.incoming.resolve(ALICE, str(item_id)) is not None
    assert there.asked == []


@both_databases
async def test_a_sender_sees_the_same_for_every_person(
    here: Side, there: Elsewhere, clock: Clock
) -> None:
    for name, extra in (("carol", {"is_active": False}), ("dave", {}), ("erin", {})):
        await add_person(here.factory, f"{name}@example.com", name, **extra)
    await here.replica.know(A)
    await here.incoming.block("dave@example.com", "@bob@a.example.org")
    for number in range(MAX_PENDING_PER_INSTANCE):
        await receive(here, f"old-{number}", email="erin@example.com")
    there.profiles["bob"] = profile()

    seen = {}
    for name in ("alice", "nobody", "carol", "dave", "erin"):
        there.network.calls.clear()
        there.resources[f"new-{name}"] = metadata()
        await there.tell(here, f"new-{name}", recipient=name)
        await settle(here.replica.runtime.intake)
        # An hour later nothing else happened either.
        clock.advance(hours=1)
        await settle(here.replica.runtime.intake)
        await settle(here.replica.runtime.outbox_worker)
        await here.sharing.maintain()
        seen[name] = [
            (what.replace(name, "X"), who.replace(name, "X")) for what, who in there.asked
        ]
    assert list(seen.values()) == [[("GET resources/grant/new-X", "@X@here.example.org")]] * 5
    # But only alice got it.
    stored = await here.replica.rows(FederationInboundItemRow)
    new = [row.recipient_email for row in stored if row.remote_id.startswith("new-")]
    assert new == [ALICE]
    assert (await here.replica.service.status()).dropped_items == 1


@both_databases
async def test_a_share_that_waits_does_not_refresh_a_known_profile(
    here: Side, there: Elsewhere, clock: Clock
) -> None:
    """Bob's profile was read long ago. Reading it again now would confirm that alice exists."""
    there.profiles["bob"] = profile()
    await here.incoming.accept(ALICE, str(await receive(here, "g-1")))
    clock.advance(days=40)
    there.network.calls.clear()
    item_id = str(await receive(here, "g-2"))
    await here.sharing.maintain()
    assert there.asked == []
    await here.incoming.accept(ALICE, item_id)
    clock.advance(hours=1)
    await here.sharing.maintain()
    assert there.asked == [("GET profiles/bob", "instance")]


@both_databases
async def test_an_overtaken_change_brings_nothing_back(here: Side) -> None:
    """One controller read the share, and before it wrote it, another one handled its end."""
    overtaken = await change(here, "g-1", 1)
    ended = await change(here, "g-1", 2, status="revoked")
    # While the newer event still waits, and after it was handled.
    assert await here.incoming.receive(overtaken) is None
    assert await here.deliver(ended) is None
    assert await here.incoming.receive(overtaken) is None
    # Also when the old event arrives once more, which only means another read.
    again = await change(here, "g-1", 1, status="revoked")
    assert await here.deliver(overtaken) is None
    assert await here.replica.count(FederationInboundSyncRow) == 1
    assert await here.deliver(again) is None
    assert (await items(here), here.announced) == ([], [])
    # A newer state than the event named is no reason to wait.
    ahead = await change(here, "g-2", 1)
    assert ahead.resource is not None
    newer = replace(ahead, resource=ahead.resource.model_copy(update={"version": 4}))
    assert await here.deliver(newer) is not None


@both_databases
async def test_waiting_items_are_limited_per_instance_and_overall(here: Side) -> None:
    from cognis.core.federation.identity import canonicalize_origin

    instances = [canonicalize_origin(f"https://i{number}.example.org") for number in range(6)]
    for origin in instances:
        for number in range(MAX_PENDING_PER_INSTANCE + 1):
            await receive(here, f"g-{number}", origin=origin)
    waiting = await here.incoming.list_items(ALICE, limit=100)
    assert (waiting.pending_count, len(waiting.items)) == (MAX_PENDING, 100)
    rows = await here.replica.rows(FederationInstanceRow)
    assert {row.origin: row.dropped_items for row in rows} == {
        **dict.fromkeys(instances[:5], 1),
        instances[5]: MAX_PENDING_PER_INSTANCE + 1,
    }
    # Those that were answered do not count.
    await here.incoming.accept(ALICE, waiting.items[0].item_id)
    assert await receive(here, "one-more", origin=instances[5]) is not None


async def send_and_withdraw(side: Side, name: str, **options: Any) -> str | None:
    item_id = await receive(side, name, **options)
    await receive(side, name, 2, status="revoked", **options)
    return item_id


@both_databases
async def test_withdrawing_and_sending_again_gets_nobody_past_the_limits(
    here: Side, clock: Clock
) -> None:
    for number in range(MAX_PENDING_PER_INSTANCE * 2):
        await receive(here, f"g-{number}")
        clock.advance(seconds=30)
        await receive(here, f"g-{number}", 2, status="revoked")
        clock.advance(seconds=30)
    # Each notice needed a place, and none of them came back.
    assert len(here.announced) == MAX_PENDING_PER_INSTANCE
    listed = await here.incoming.list_items(ALICE)
    assert (listed.items, listed.pending_count) == ([], 0)
    [instance] = await here.replica.rows(FederationInstanceRow)
    assert instance.dropped_items == MAX_PENDING_PER_INSTANCE

    # A day after it arrived, not after it was withdrawn, an item gives its place back.
    clock.advance(hours=24, minutes=-MAX_PENDING_PER_INSTANCE * 2, seconds=-1)
    assert await receive(here, "too-early") is None
    clock.advance(seconds=1)
    assert await receive(here, "first-again") is not None
    assert await receive(here, "second-again") is None
    clock.advance(minutes=1)
    assert await receive(here, "second-again", 2) is not None


@both_databases
async def test_withdrawn_items_of_many_instances_fill_the_overall_limit(here: Side) -> None:
    from cognis.core.federation.identity import canonicalize_origin

    for host in range(MAX_PENDING // MAX_PENDING_PER_INSTANCE):
        origin = canonicalize_origin(f"https://i{host}.example.org")
        for number in range(MAX_PENDING_PER_INSTANCE):
            await send_and_withdraw(here, f"g-{number}", origin=origin)
    assert len(here.announced) == MAX_PENDING
    assert await receive(here, "one-more", origin=B) is None


@both_databases
async def test_only_unanswered_items_that_needed_an_answer_keep_a_place(
    here: Side, there: Elsewhere
) -> None:
    there.profiles["bob"] = profile()
    # Alice reacted to these before they were withdrawn.
    for number in range(MAX_PENDING_PER_INSTANCE):
        name = f"answered-{number}"
        item_id = str(await receive(here, name))
        there.resources[name] = metadata()
        await (here.incoming.accept if number % 2 else here.incoming.open)(ALICE, item_id)
        await receive(here, name, 2, status="revoked")
    # These needed no answer when they arrived, whatever the instance is trusted for later.
    await here.replica.set("trusted_instances", [A])
    for number in range(MAX_PENDING + 1):
        assert await send_and_withdraw(here, f"trusted-{number}") is not None
    await here.replica.set("trusted_instances", [])
    for origin in (A, B):
        for number in range(MAX_PENDING_PER_INSTANCE):
            assert await receive(here, f"new-{number}", origin=origin) is not None
        assert await receive(here, "one-more", origin=origin) is None


@both_databases
async def test_items_are_listed_in_pages(here: Side, clock: Clock) -> None:
    for number in range(5):
        # Two at the same moment, so the order needs more than the time.
        clock.advance(minutes=number % 2)
        await receive(here, f"g-{number}", kind="document" if number else "project")
    seen, cursor = [], None
    while True:
        page = await here.incoming.list_items(ALICE, limit=2, cursor=cursor)
        seen += [item.item_id for item in page.items]
        if (cursor := page.next_cursor) is None:
            break
    assert len(seen) == len(set(seen)) == 5
    assert seen == [item.item_id for item in await items(here)]
    assert [item.kind for item in await items(here, kind="project")] == ["project"]
    assert await items(here, "carol@example.com") == []
    assert await refused(here.incoming.list_items(ALICE, cursor="nonsense")) == (
        422,
        "validation_error",
    )


# --- Declining and blocking ---


@both_databases
async def test_a_decline_holds_here_and_is_repeated_there(
    here: Side, there: Elsewhere, clock: Clock
) -> None:
    item_id = str(await receive(here, "g-1"))
    await here.incoming.accept(ALICE, item_id)
    there.network.calls.clear()
    there.network.instances[A] = unreachable
    assert (await here.incoming.decline(ALICE, item_id)).status == "declined"
    assert await here.incoming.resolve(ALICE, item_id) is None
    outbox = here.replica.runtime.outbox_worker
    await settle(outbox)
    assert (there.declined, await here.replica.count(FederationOutboxRow)) == ([], 1)
    # The owner knows nothing yet and changes the grant.
    await receive(here, "g-1", 2)
    assert (await here.incoming.get(ALICE, item_id)).status == "declined"

    # Then it has federation switched off, which looks like an unknown grant.
    async def off(_: Any) -> Any:
        return answer(404)

    there.network.instances[A] = off
    clock.advance(minutes=2)
    await settle(outbox)
    assert await here.replica.count(FederationOutboxRow) == 1

    there.network.instances[A] = there
    clock.advance(minutes=5)
    await settle(outbox)
    assert there.declined == [("g-1", "@alice@here.example.org")]
    assert await here.replica.count(FederationOutboxRow) == 0
    await here.incoming.decline(ALICE, item_id)
    assert await here.replica.count(FederationOutboxRow) == 0


@both_databases
async def test_a_decline_is_given_up_after_two_weeks(
    here: Side, there: Elsewhere, clock: Clock
) -> None:
    there.network.instances[A] = unreachable
    await here.incoming.decline(ALICE, str(await receive(here, "g-1")))
    for _ in range(60):
        await settle(here.replica.runtime.outbox_worker)
        if not await here.replica.count(FederationOutboxRow):
            break
        clock.advance(hours=7)
    assert clock.now.day == 15
    assert (await items(here))[0].status == "declined"


@both_databases
@pytest.mark.parametrize("whole_instance", [False, True])
async def test_a_block_declines_what_it_covers_and_keeps_the_rest_out(
    here: Side, whole_instance: bool
) -> None:
    await add_person(here.factory, "carol@example.com", "carol")
    bobs = [str(await receive(here, name)) for name in ("b-1", "b-2", "b-3")]
    await here.incoming.accept(ALICE, bobs[0])
    await receive(here, "b-3", 2, status="revoked")
    annas = str(await receive(here, "a-1", owner_handle="@anna@a.example.org"))
    others = str(await receive(here, "o-1", origin=B))
    carols = str(await receive(here, "c-1", email="carol@example.com"))
    target = "https://a.example.org" if whole_instance else "@bob@A.example.org"
    block = await here.incoming.block(ALICE, target)
    assert (block.instance, block.person is None) == ("a.example.org", whole_instance)
    assert (await here.incoming.block(ALICE, target)).block_id == block.block_id

    async def statuses() -> list[str]:
        mine = [(await here.incoming.get(ALICE, ref)).status for ref in (*bobs, annas, others)]
        return [*mine, (await here.incoming.get("carol@example.com", carols)).status]

    expected = [
        "declined",
        "declined",
        "revoked",
        "declined" if whole_instance else "pending",
        "pending",
        "pending",
    ]
    assert await statuses() == expected
    declined = {row.resource_id for row in await here.replica.rows(FederationOutboxRow)}
    assert declined == {"b-1", "b-2"} | ({"a-1"} if whole_instance else set())
    assert await receive(here, "b-4") is None
    assert (
        await receive(here, "a-2", owner_handle="@anna@a.example.org") is None
    ) == whole_instance

    assert await refused(here.incoming.unblock("carol@example.com", block.block_id)) == (
        404,
        "not_found",
    )
    await here.incoming.unblock(ALICE, block.block_id)
    assert await here.incoming.list_blocks(ALICE) == []
    assert await statuses() == expected
    assert await receive(here, "b-5") is not None


@both_databases
async def test_declining_can_block_as_well(here: Side) -> None:
    first = str(await receive(here, "g-1"))
    second = str(await receive(here, "g-2"))
    await here.incoming.decline(ALICE, first, block="person")
    assert (await here.incoming.get(ALICE, second)).status == "declined"
    [block] = await here.incoming.list_blocks(ALICE)
    assert block.person is not None and block.person.handle == "@bob@a.example.org"
    for target in ("", "https://", "@bob@", "alice@here.example.org", "here.example.org"):
        assert (await refused(here.incoming.block(ALICE, target)))[0] == 422, target
    assert await refused(here.incoming.block(ALICE, "c.example.org")) == (404, "not_found")
    assert await here.replica.count(FederationUserBlockRow) == 1


# --- Opening, and the state of federation ---


@both_databases
async def test_opening_reads_the_current_state(here: Side, there: Elsewhere) -> None:
    item_id = str(await receive(here, "g-1"))
    there.resources["g-1"] = metadata(2, title="New title")
    there.profiles["bob"] = profile()
    opened = await here.incoming.open(ALICE, item_id)
    # Looking at it accepts nothing.
    assert (opened.title, opened.status, opened.available) == ("New title", "pending", True)
    assert there.asked == [
        ("GET resources/grant/g-1", "@alice@here.example.org"),
        ("GET profiles/bob", "instance"),
    ]
    await here.incoming.accept(ALICE, item_id)
    # No answer means unavailable for now, and never that it ended.
    del there.resources["g-1"]
    opened = await here.incoming.open(ALICE, item_id)
    assert (opened.status, opened.available) == ("accepted", False)
    there.resources["g-1"] = metadata(3, status="revoked", title="", owner_name="")
    opened = await here.incoming.open(ALICE, item_id)
    assert (opened.status, opened.title, opened.available) == ("revoked", "New title", False)
    asked = len(there.asked)
    assert (await here.incoming.open(ALICE, item_id)).status == "revoked"
    assert len(there.asked) == asked


@both_databases
async def test_without_federation_items_wait_and_nothing_is_asked(
    here: Side, there: Elsewhere
) -> None:
    accepted, pending = [str(await receive(here, name)) for name in ("g-1", "g-2")]
    await here.incoming.accept(ALICE, accepted)
    there.network.calls.clear()
    for setting, off, on in (("mode", "off", "open"), ("blocked_instances", [A], [])):
        await here.replica.set(setting, off)
        assert [item.available for item in await items(here)] == [False, False]
        assert await here.incoming.resolve(ALICE, accepted) is None
        assert (await here.incoming.open(ALICE, accepted)).available is False
        assert await refused(here.incoming.accept(ALICE, pending)) == (409, "federation_inactive")
        await here.sharing.maintain()
        assert there.asked == []
        await here.replica.set(setting, on)
        assert await here.incoming.resolve(ALICE, accepted) is not None
    # Declining works all the same, and the owner hears of it later.
    await here.replica.set("mode", "off")
    assert (await here.incoming.decline(ALICE, pending)).status == "declined"
    await settle(here.replica.runtime.outbox_worker)
    assert there.declined == []
    await here.replica.set("mode", "open")
    await settle(here.replica.runtime.outbox_worker)
    assert [name for name, _ in there.declined] == ["g-2"]


@both_databases
async def test_a_disabled_person_can_use_nothing(here: Side) -> None:
    item_id = str(await receive(here, "g-1"))
    await here.incoming.accept(ALICE, item_id)
    async with here.factory() as session:
        await session.execute(update(User).values(is_active=False))
        await session.commit()
    assert await here.incoming.resolve(ALICE, item_id) is None
    assert await refused(here.incoming.accept(ALICE, item_id)) == (404, "not_found")
    # Disabled between the intake's look and the handler.
    assert await receive(here, "g-2") is None


@both_databases
async def test_old_ended_items_and_forgotten_people_are_removed(here: Side, clock: Clock) -> None:
    revoked = str(await receive(here, "g-1"))
    await receive(here, "g-1", 2, status="revoked")
    declined = str(await receive(here, "g-2", owner_handle="@anna@a.example.org"))
    await here.incoming.decline(ALICE, declined)
    clock.advance(days=29)
    await here.sharing.maintain()
    assert len(await items(here)) == 2
    clock.advance(days=2)
    await here.sharing.maintain()
    # The owner might not know about a decline, and would bring the item back.
    assert [item.item_id for item in await items(here)] == [declined]
    assert revoked != declined
    people = await here.replica.rows(FederatedPrincipalRow)
    assert [person.username for person in people] == ["anna"]
    # A late event about what was forgotten creates nothing.
    assert await receive(here, "g-1", 2, status="revoked") is None


# --- Two controllers ---


postgres = pytest.mark.parametrize("backend", ["postgres"])


@pytest.fixture
async def other(cluster: Cluster, here: Side, tmp_path: Path) -> Side:
    """A second controller of the same instance."""
    return Side(await cluster.replica(), tmp_path)


@postgres
async def test_an_event_handled_twice_at_once_makes_one_item(here: Side, other: Side) -> None:
    for number in range(8):
        arrived = await change(here, f"g-{number}")
        results = await asyncio.gather(
            *(side.deliver(arrived) for side in (here, other, here, other))
        )
        assert len(set(results)) == 1
    assert await here.replica.count(FederationInboundItemRow) == 8
    assert await here.replica.count(InboxNotificationRow) == 8
    assert len(here.announced) + len(other.announced) == 8


@postgres
async def test_the_limit_holds_when_both_controllers_receive(here: Side, other: Side) -> None:
    arrived = [await change(here, f"g-{number}") for number in range(MAX_PENDING_PER_INSTANCE + 5)]
    await asyncio.gather(
        *((other if number % 2 else here).deliver(one) for number, one in enumerate(arrived))
    )
    assert await here.replica.count(FederationInboundItemRow) == MAX_PENDING_PER_INSTANCE
    [instance] = await here.replica.rows(FederationInstanceRow)
    assert instance.dropped_items == 5


@postgres
async def test_the_limit_holds_when_both_controllers_receive_and_withdraw(
    here: Side, other: Side
) -> None:
    shares = [await change(here, f"g-{number}") for number in range(MAX_PENDING_PER_INSTANCE * 2)]

    async def loop(side: Side, mine: list[Any]) -> None:
        for share in mine:
            await side.deliver(share)
            await side.deliver(await change(side, share.resource_id, 2, status="revoked"))

    await asyncio.gather(loop(here, shares[::2]), loop(other, shares[1::2]))
    assert await here.replica.count(InboxNotificationRow) == MAX_PENDING_PER_INSTANCE
    assert await here.replica.count(FederationInboundItemRow) == MAX_PENDING_PER_INSTANCE


@postgres
async def test_a_locked_account_does_not_show_in_what_is_read(here: Side, there: Elsewhere) -> None:
    for name in ("alice", "nobody"):
        there.resources[f"g-{name}"] = metadata()
        await there.tell(here, f"g-{name}", recipient=name)
    async with here.factory() as busy:
        await lock_user(busy, ALICE)
        async with running(here.replica.runtime.intake):
            await eventually(lambda: len(there.asked) == 2, seconds=3)
            await asyncio.sleep(0.2)
            assert await items(here) == []
            await busy.commit()
            await settle(here.replica.runtime.intake)
    assert len(await items(here)) == 1
    assert len(there.asked) == 2


@postgres
async def test_answers_and_changes_at_the_same_time_end_in_one_state(
    here: Side, other: Side
) -> None:
    for number in range(8):
        first, second = (
            str(await receive(here, f"r-{number}")),
            str(await receive(here, f"d-{number}")),
        )
        revoke = await change(here, f"r-{number}", 2, status="revoked")
        update_ = await change(here, f"d-{number}", 2, title="Changed")
        await asyncio.gather(
            here.incoming.accept(ALICE, first),
            other.deliver(revoke),
            here.incoming.decline(ALICE, second),
            other.deliver(update_),
            return_exceptions=True,
        )
        # An end always wins, in either order.
        assert (await here.incoming.get(ALICE, first)).status == "revoked"
        assert (await here.incoming.get(ALICE, second)).status == "declined"
    assert {row.resource_id for row in await here.replica.rows(FederationOutboxRow)} == {
        f"d-{number}" for number in range(8)
    }


@postgres
async def test_nothing_gets_past_a_block_that_is_being_made(here: Side, other: Side) -> None:
    await here.replica.know(A, B, C)
    for number in range(8):
        arrived = await change(other, f"g-{number}")
        racers = [
            here.incoming.block(ALICE, "@bob@a.example.org"),
            other.deliver(arrived),
        ]
        block, _ = await asyncio.gather(*racers)
        assert [item.status for item in await items(here) if item.status != "declined"] == []
        await here.incoming.unblock(ALICE, block.block_id)
