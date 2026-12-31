"""Short handles: names on a domain of one's own, and who may appear under them."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from cognis.core.federation.access import SharedType
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.identity import canonicalize_origin
from cognis.core.federation.transport import FederationResponse, FederationUnreachableError
from cognis.core.project_management import ProjectManagementService
from cognis.store.federation_models import FederatedPrincipalRow, FederationOutboxRow
from cognis.store.models import User
from cognis.store.queries import disable_user, update_user
from cognis.store.usernames import UsernameError
from tests.unit.federation_env import (
    ALICE,
    A,
    B,
    Call,
    Clock,
    Cluster,
    Network,
    add_person,
    answer,
    config,
    database,
)
from tests.unit.federation_sharing_env import (
    PROJECT,
    TABLES,
    WEBFINGER,
    Elsewhere,
    Side,
    change,
    profile,
)

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])

DOMAIN = canonicalize_origin("https://example.org")
SHORT = "@bob@example.org"
BOB = "@bob@a.example.org"
ASKED = f"GET {WEBFINGER}acct%3Abob%40example.org"


def names(handle: str, **changes: Any) -> dict[str, Any]:
    """What a domain serves for a person, written as the spec shows it."""
    username, host = handle.removeprefix("@").split("@")
    return {
        "subject": f"acct:{username}@{host}",
        "links": [{"rel": "https://cognis.run/ns/federation", "href": f"https://{host}"}],
        **changes,
    }


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    return Clock(monkeypatch)


@pytest.fixture
def backend() -> str:
    """Questions about answers do not depend on the database."""
    return "sqlite"


@pytest.fixture
async def cluster(
    backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> AsyncIterator[Cluster]:
    async with database(backend, tmp_path, tables=(*TABLES, "retired_usernames")) as db:
        opened = Cluster(db, config(monkeypatch, tmp_path), Network(), monkeypatch)
        yield opened
        await opened.close()


@pytest.fixture
async def here(cluster: Cluster, tmp_path: Path) -> Side:
    side = Side(await cluster.replica(), tmp_path)
    side.sharing.access.register(SharedType.PROJECT, PROJECT)
    await add_person(side.factory, ALICE, "alice", name="Alice Example")
    return side


@pytest.fixture
def there(cluster: Cluster) -> Elsewhere:
    """Bob's instance. He claims a short handle there."""
    instance = Elsewhere(cluster.network)
    instance.profiles["bob"] = profile(short_handle=SHORT)
    return instance


@pytest.fixture
def domain(cluster: Cluster) -> Elsewhere:
    """Bob's own domain, which is no instance and points to him."""
    site = Elsewhere(cluster.network, DOMAIN)
    site.accounts["acct:bob@example.org"] = names(BOB)
    return site


async def find(side: Side, query: str) -> Any:
    return await side.people.search(query)


async def shown(side: Side, handle: str = BOB) -> str | None:
    """The short handle that people here see for somebody who is known."""
    username, _, host = handle.removeprefix("@").partition("@")
    for row in await side.replica.rows(FederatedPrincipalRow):
        person = await side.people.person(row.principal_id)
        assert person is not None
        if person.handle == handle:
            return person.short_handle
    raise AssertionError(f"{username} on {host} is not known")


def silent(site: Elsewhere) -> None:
    """Let a site answer nothing any more."""

    async def nothing(call: Call) -> FederationResponse:
        raise FederationUnreachableError

    site.network.instances[site.origin] = nothing


# --- Finding people elsewhere ---


@both_databases
async def test_a_short_handle_leads_to_the_person_when_both_sides_agree(
    here: Side, there: Elsewhere, domain: Elsewhere
) -> None:
    found = await find(here, "@Bob@EXAMPLE.org")
    assert found.lookup == "found"
    [bob] = found.people
    # The identity stays the one on the instance; the short handle is only shown with it.
    assert (bob.handle, bob.instance, bob.short_handle) == (BOB, "a.example.org", SHORT)
    [row] = await here.replica.rows(FederatedPrincipalRow)
    assert (bob.target_ref, row.username) == (row.principal_id, "bob")
    # The domain as an instance, and at the same time what it says without knowing who asks.
    assert sorted(domain.asked) == [(ASKED, ""), ("GET profiles/bob", "instance")]
    assert there.asked == [("GET profiles/bob", "instance")]

    # Found by the full handle, the profile's claim is checked with the domain as well.
    there.network.calls.clear()
    [again] = (await find(here, BOB)).people
    assert again == bob
    assert (there.signed, domain.asked) == ([("GET profiles/bob", "instance")], [(ASKED, "")])

    # An instance that knows the name itself comes first.
    domain.profiles["bob"] = {**profile(), "handle": SHORT, "display_name": "Another Bob"}
    [other] = (await find(here, SHORT)).people
    assert (other.handle, other.short_handle) == (SHORT, None)
    assert await shown(here) is None


async def test_a_host_that_does_not_answer_is_waited_for_once(here: Side, cluster: Cluster) -> None:
    """Both questions wait there together, and not one after the other."""
    waiting = asyncio.Barrier(2)

    async def down(call: Call) -> FederationResponse:
        async with asyncio.timeout(5):
            await waiting.wait()
        raise FederationUnreachableError

    cluster.network.instances[DOMAIN] = down
    assert (await find(here, SHORT)).lookup == "unreachable"
    await claims(here, ALICE, "@alice@example.org")
    assert await here.people.local_query("@alice@example.org") == "@alice@example.org"
    assert len(cluster.network.calls) == 4


async def test_somebody_on_an_instance_is_found_while_it_does_not_say_whom_it_names(
    here: Side, there: Elsewhere
) -> None:
    async def silent_webfinger(call: Call) -> FederationResponse:
        if call.target.startswith(WEBFINGER):
            await asyncio.Event().wait()
        return await there(call)

    del there.profiles["bob"]["short_handle"]
    there.network.instances[there.origin] = silent_webfinger
    async with asyncio.timeout(5):
        assert (await find(here, BOB)).lookup == "found"


@pytest.mark.parametrize("claim", [None, "@ben@example.org", "@bob@example.net", "bob", "@@"])
async def test_a_domain_cannot_give_its_name_to_somebody_who_does_not_claim_it(
    here: Side, there: Elsewhere, domain: Elsewhere, claim: str | None
) -> None:
    there.profiles["bob"] = profile(short_handle=claim)
    found = await find(here, SHORT)
    assert (found.people, found.lookup) == ([], "not_found")
    # Nobody here searched for bob, so nothing about him is kept.
    assert await here.replica.rows(FederatedPrincipalRow) == []


def link(href: Any) -> list[dict[str, Any]]:
    return [{"rel": "https://cognis.run/ns/federation", "href": href}]


OTHER_ANSWERS: dict[str, Any] = {
    "nothing": None,
    "somebody_else": names("@ben@a.example.org"),
    "another_instance": names("@bob@b.example.org"),
    "itself": names(SHORT),
    "subject_of_the_domain": names(BOB, subject="acct:bob@example.org"),
    "subject_without_scheme": names(BOB, subject="@bob@a.example.org"),
    "subject_with_at": names(BOB, subject="acct:@bob@a.example.org"),
    "subject_url": names(BOB, subject="https://a.example.org/bob"),
    "subject_list": names(BOB, subject=["acct:bob@a.example.org"]),
    "subject_lookalike": names(BOB, subject="acct:bob@\u0430.example.org"),
    "no_link": names(BOB, links=[]),
    "links_object": names(BOB, links=link("https://a.example.org")[0]),
    "other_link": names(BOB, links=[{"rel": "self", "href": "https://a.example.org"}]),
    "two_links": names(BOB, links=link("https://a.example.org") * 2),
    "link_elsewhere": names(BOB, links=link("https://b.example.org")),
    "link_inside": names(BOB, links=link("https://127.0.0.1")),
    "link_with_path": names(BOB, links=link("https://a.example.org/x")),
    "link_http": names(BOB, links=link("http://a.example.org")),
    "link_null": names(BOB, links=link(None)),
    "html": b"<html>It works!</html>",
    "json_list": b"[]",
    "two_subjects": b'{"subject": "acct:bob@a.example.org", "subject": "acct:ben@a.example.org"}',
    "nested": b"[" * 10_000,
    "too_large": {**names(BOB), "padding": "x" * 17_000},
}


@pytest.mark.parametrize("kind", OTHER_ANSWERS)
async def test_nobody_appears_under_a_name_that_its_domain_does_not_give_them(
    here: Side, there: Elsewhere, domain: Elsewhere, kind: str
) -> None:
    served = OTHER_ANSWERS[kind]
    domain.accounts = {} if served is None else {"acct:bob@example.org": served}
    [bob] = (await find(here, BOB)).people
    assert (bob.handle, bob.short_handle) == (BOB, None)
    assert (await find(here, SHORT)).people == []
    # And whatever it said, only fixed paths of the instance were asked, and of the domain.
    assert {call.origin for call in there.network.calls} <= {A, B, DOMAIN}
    assert {call.target for call in there.network.calls} <= {
        "/federation/v1/profiles/bob",
        "/federation/v1/profiles/ben",
        f"{WEBFINGER}acct%3Abob%40a.example.org",
        f"{WEBFINGER}acct%3Abob%40example.org",
    }


@both_databases
async def test_a_name_goes_when_its_domain_takes_it_back(
    here: Side, there: Elsewhere, domain: Elsewhere, clock: Clock
) -> None:
    await find(here, BOB)
    assert await shown(here) == SHORT
    # Whoever searches learns it at once, and with them everybody here.
    domain.accounts.clear()
    assert (await find(here, SHORT)).model_dump() == {
        "people": [],
        "lookup": "not_found",
        "local_username": None,
    }
    assert await shown(here) is None

    domain.accounts["acct:bob@example.org"] = names(BOB)
    await find(here, BOB)
    assert await shown(here) == SHORT
    # Without any search, on the next day at the latest.
    domain.accounts.clear()
    clock.advance(hours=24)
    assert await shown(here) is None
    await here.people.refresh_due()
    assert await shown(here) is None


@both_databases
async def test_a_name_goes_when_the_person_or_their_instance_drops_it(
    here: Side, there: Elsewhere, domain: Elsewhere
) -> None:
    await find(here, BOB)
    there.profiles["bob"] = profile(version=2)
    await find(here, BOB)
    assert await shown(here) is None
    there.profiles["bob"] = profile(version=3, short_handle=SHORT)
    await find(here, SHORT)
    assert await shown(here) == SHORT
    # He has another one now, and that domain does not answer.
    silent(Elsewhere(there.network, canonicalize_origin("https://example.net")))
    there.profiles["bob"] = profile(version=4, short_handle="@bob@example.net")
    await find(here, BOB)
    assert await shown(here) is None
    there.profiles["bob"] = profile(version=5, short_handle=SHORT)
    await find(here, SHORT)
    assert await shown(here) == SHORT
    there.profiles.clear()
    assert (await find(here, BOB)).people == []
    assert await shown(here) is None


@both_databases
async def test_a_domain_that_is_down_keeps_a_name_for_a_day(
    here: Side, there: Elsewhere, domain: Elsewhere, clock: Clock
) -> None:
    await find(here, BOB)
    silent(domain)
    clock.advance(hours=23)
    await find(here, BOB)
    assert await shown(here) == SHORT
    # Asking again did not make it younger.
    clock.advance(hours=1)
    assert await shown(here) is None
    found = await find(here, SHORT)
    assert (found.people, found.lookup) == ([], "unreachable")


@both_databases
async def test_a_name_in_use_is_confirmed_before_it_expires(
    here: Side, there: Elsewhere, domain: Elsewhere, clock: Clock
) -> None:
    await find(here, BOB)
    working = domain.network.instances[DOMAIN]
    for hour in range(1, 73):
        clock.advance(hours=1)
        # The domain has a break just when its turn comes, every time.
        if hour % 21 in (20, 0, 1):
            silent(domain)
        else:
            domain.network.instances[DOMAIN] = working
        await here.sharing.maintain()
        assert await shown(here) == SHORT, hour
    # Not more often than it needs.
    assert len(domain.asked) <= 12


@both_databases
async def test_two_people_never_share_a_name(
    here: Side, there: Elsewhere, domain: Elsewhere, cluster: Cluster, tmp_path: Path
) -> None:
    """Both claim it, on one instance or on two. Its domain says whose it is."""
    ben, zoe = "@ben@a.example.org", "@zoe@b.example.org"
    there.profiles["ben"] = profile("ben", short_handle=SHORT)
    other = Elsewhere(there.network, B)
    other.profiles["zoe"] = {**profile("zoe", short_handle=SHORT), "handle": zoe}
    for handle in (BOB, ben, zoe):
        await find(here, handle)
    assert [await shown(here, handle) for handle in (BOB, ben, zoe)] == [SHORT, None, None]
    # The domain moves on, and the name moves with it, without asking about bob again.
    domain.accounts["acct:bob@example.org"] = names(zoe)
    [found] = (await find(here, SHORT)).people
    assert (found.handle, found.short_handle) == (zoe, SHORT)
    assert [await shown(here, handle) for handle in (BOB, ben, zoe)] == [None, None, SHORT]

    # A domain that names whoever asks at the moment gives it to one of them.
    second = Side(await cluster.replica(), tmp_path)
    for _ in range(5):
        both_ask = asyncio.Barrier(2)

        async def flatters(call: Call, barrier: asyncio.Barrier = both_ask) -> FederationResponse:
            await barrier.wait()
            return answer(200, names(BOB if call.replica == second.replica.name else zoe))

        there.network.instances[DOMAIN] = flatters
        await asyncio.gather(find(here, zoe), find(second, BOB))
        holders = [await shown(here, handle) for handle in (BOB, ben, zoe)]
        assert holders.count(SHORT) <= 1


@both_databases
async def test_an_old_answer_does_not_take_a_name_back(
    here: Side, there: Elsewhere, domain: Elsewhere, clock: Clock
) -> None:
    """The domain moves from bob to zoe while its answer about bob is still on the way."""
    zoe = "@zoe@b.example.org"
    Elsewhere(there.network, B).profiles["zoe"] = {
        **profile("zoe", short_handle=SHORT),
        "handle": zoe,
    }
    late, arrived = asyncio.Event(), asyncio.Event()

    async def slowly(call: Call) -> FederationResponse:
        arrived.set()
        await late.wait()
        return answer(200, names(BOB))

    there.network.instances[DOMAIN] = slowly
    search = asyncio.create_task(find(here, BOB))
    await arrived.wait()
    clock.advance(seconds=5)
    domain.accounts["acct:bob@example.org"] = names(zoe)
    there.network.instances[DOMAIN] = domain
    await find(here, zoe)
    assert await shown(here, zoe) == SHORT
    late.set()
    await search
    assert [await shown(here, handle) for handle in (BOB, zoe)] == [None, SHORT]


@both_databases
@pytest.mark.parametrize("stored_first", ["no", "yes"])
async def test_an_old_no_does_not_beat_a_newer_yes(
    here: Side, there: Elsewhere, domain: Elsewhere, clock: Clock, stored_first: str
) -> None:
    """The domain gives the name back while a slow lookup still has its no."""
    await find(here, BOB)
    late, arrived = asyncio.Event(), asyncio.Event()

    async def slowly(call: Call) -> FederationResponse:
        arrived.set()
        await late.wait()
        return answer(404)

    there.network.instances[DOMAIN] = slowly
    clock.advance(minutes=5)
    slow = asyncio.create_task(find(here, BOB))
    await arrived.wait()
    clock.advance(seconds=5)
    there.network.instances[DOMAIN] = domain
    if stored_first == "yes":
        await find(here, BOB)
        late.set()
        await slow
    else:
        both, again = asyncio.Event(), asyncio.Event()

        async def yes(call: Call) -> FederationResponse:
            again.set()
            await both.wait()
            return answer(200, names(BOB))

        there.network.instances[DOMAIN] = yes
        fast = asyncio.create_task(find(here, BOB))
        await again.wait()
        clock.advance(seconds=5)
        late.set()
        await slow
        assert await shown(here) is None
        both.set()
        await fast
    assert await shown(here) == SHORT


@both_databases
async def test_a_late_profile_without_the_claim_takes_nothing_from_the_next_holder(
    here: Side, there: Elsewhere, domain: Elsewhere, clock: Clock
) -> None:
    """The domain named bob, whose profile is slow. Meanwhile it names zoe, who claims it."""
    zoe = "@zoe@b.example.org"
    Elsewhere(there.network, B).profiles["zoe"] = {
        **profile("zoe", short_handle=SHORT),
        "handle": zoe,
    }
    late, arrived = asyncio.Event(), asyncio.Event()

    async def slowly(call: Call) -> FederationResponse:
        arrived.set()
        await late.wait()
        return answer(200, profile())

    there.network.instances[A] = slowly
    search = asyncio.create_task(find(here, SHORT))
    await arrived.wait()
    clock.advance(seconds=5)
    domain.accounts["acct:bob@example.org"] = names(zoe)
    await find(here, zoe)
    clock.advance(seconds=5)
    late.set()
    assert (await search).lookup == "not_found"
    assert await shown(here, zoe) == SHORT


@both_databases
async def test_a_no_counts_from_when_the_domain_was_asked(
    here: Side,
    there: Elsewhere,
    domain: Elsewhere,
    clock: Clock,
    cluster: Cluster,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lookup that began first but asked the domain last has the newest answer."""
    second = Side(await cluster.replica(), tmp_path)
    late, arrived = asyncio.Event(), asyncio.Event()
    policy = second.replica.service.policy
    read = policy.read

    async def slowly() -> Any:
        if any(call.replica == second.replica.name for call in there.network.calls):
            arrived.set()
            await late.wait()
        return await read()

    monkeypatch.setattr(policy, "read", slowly)
    slow = asyncio.create_task(find(second, BOB))
    await arrived.wait()
    clock.advance(seconds=5)
    await find(here, BOB)
    assert await shown(here) == SHORT
    clock.advance(seconds=5)
    domain.accounts.clear()
    late.set()
    await slow
    assert await shown(here) is None


@both_databases
async def test_an_old_answer_does_not_bring_a_name_back(
    here: Side, there: Elsewhere, domain: Elsewhere, clock: Clock, cluster: Cluster, tmp_path: Path
) -> None:
    """One controller still has the domain's yes when another one learns that it ended."""
    await find(here, BOB)
    late, arrived = asyncio.Event(), asyncio.Event()

    async def slowly(call: Call) -> FederationResponse:
        arrived.set()
        await late.wait()
        return answer(200, names(BOB))

    there.network.instances[DOMAIN] = slowly
    clock.advance(minutes=5)
    search = asyncio.create_task(find(here, BOB))
    await arrived.wait()
    clock.advance(seconds=5)
    domain.accounts.clear()
    there.network.instances[DOMAIN] = domain
    second = Side(await cluster.replica(), tmp_path)
    await find(second, BOB)
    assert await shown(here) is None
    late.set()
    await search
    assert await shown(here) is None
    # The domain can still give it again.
    clock.advance(seconds=5)
    domain.accounts["acct:bob@example.org"] = names(BOB)
    await find(here, SHORT)
    assert await shown(here) == SHORT


async def test_a_name_on_an_instance_is_only_its_own_to_give(
    here: Side, there: Elsewhere, domain: Elsewhere
) -> None:
    for claim in ("@alice@here.example.org", "@ben@a.example.org"):
        there.profiles["bob"] = profile(short_handle=claim)
        [bob] = (await find(here, BOB)).people
        assert bob.short_handle is None
    assert (domain.asked, there.signed) == ([], [("GET profiles/bob", "instance")] * 2)


async def test_only_who_may_federate_is_asked(
    here: Side, there: Elsewhere, domain: Elsewhere
) -> None:
    nobody = {"people": [], "lookup": None, "local_username": None}

    async def asked(query: str) -> tuple[Any, set[str]]:
        there.network.calls.clear()
        result = (await find(here, query)).model_dump()
        return result, {call.origin for call in there.network.calls}

    await here.replica.set("blocked_instances", [DOMAIN])
    assert await asked(SHORT) == (nobody, set())
    [bob] = (await find(here, BOB)).people
    assert (bob.short_handle, domain.asked) == (None, [])
    # The domain is fine, but the instance that it points to is not.
    await here.replica.set("blocked_instances", [A])
    assert await asked(SHORT) == (nobody, {DOMAIN})
    await here.replica.set("blocked_instances", [])
    await here.replica.set("mode", "allowlist")
    await here.replica.set("trusted_instances", [A])
    assert await asked(SHORT) == (nobody, set())
    [bob] = (await find(here, BOB)).people
    assert (bob.short_handle, domain.asked) == (None, [])
    await here.replica.set("trusted_instances", [A, DOMAIN])
    assert (await find(here, SHORT)).people[0].short_handle == SHORT
    await here.replica.set("mode", "off")
    assert await asked(SHORT) == (nobody, set())


async def test_a_lookalike_domain_is_another_domain_and_looks_like_one(
    here: Side, there: Elsewhere, domain: Elsewhere
) -> None:
    # The first letter of the domain is Cyrillic.
    lookalike = "@bob@\u0435xample.org"
    there.profiles["bob"] = profile(short_handle=lookalike)
    impostor = Elsewhere(there.network, canonicalize_origin("https://xn--xample-2of.org"))
    impostor.accounts["acct:bob@xn--xample-2of.org"] = names(BOB)
    [bob] = (await find(here, BOB)).people
    assert bob.short_handle == "@bob@xn--xample-2of.org"
    assert (await find(here, SHORT)).people == []


@both_databases
async def test_a_waiting_share_asks_no_domain(
    here: Side, there: Elsewhere, domain: Elsewhere, clock: Clock
) -> None:
    """The sender could own the domain, and would see there that the share arrived."""
    item_id = str(await here.deliver(await change(here, "g-1")))
    clock.advance(days=2)
    await here.sharing.maintain()
    await here.incoming.get(ALICE, item_id)
    await find(here, "bob")
    assert there.network.calls == []
    await here.incoming.accept(ALICE, item_id)
    assert domain.asked == [(ASKED, "")]
    assert (await here.incoming.get(ALICE, item_id)).owner.short_handle == SHORT
    # A share that ends unanswered leaves nothing behind that would ask later.
    await here.incoming.decline(ALICE, item_id)
    clock.advance(days=31)
    await here.sharing.maintain()
    there.network.calls.clear()
    clock.advance(days=1)
    await here.sharing.maintain()
    assert there.network.calls == []


# --- People here ---


async def claims(side: Side, email: str, handle: str | None) -> None:
    stored = await side.sharing.short_handles.claim(handle)
    async with side.factory() as session:
        await update_user(session, email, short_handle=stored)
        await session.commit()


@both_databases
async def test_a_colleague_is_found_by_their_short_handle(
    here: Side, there: Elsewhere, domain: Elsewhere
) -> None:
    await add_person(here.factory, "carol@example.com", "carol", name="Carol Example")
    await claims(here, "carol@example.com", "@caz@example.org")
    domain.accounts["acct:caz@example.org"] = names("@carol@here.example.org")
    assert await here.people.local_query("@Caz@example.org") == "@carol"
    result = await find(here, "@caz@example.org")
    assert (result.people, result.lookup, result.local_username) == ([], "found", "carol")
    project = await here.add_project(ALICE)
    service = ProjectManagementService(here.factory, remote_people=here.people)
    [found] = await service.find_recipients(project.resource_id, ALICE, "@caz@example.org")
    assert found["email"] == "carol@example.com"

    # Somebody on that domain has the name as their handle, and is not taken for carol.
    domain.profiles["caz"] = {**profile("caz"), "handle": "@caz@example.org"}
    assert await here.people.local_query("@caz@example.org") == "@caz@example.org"
    assert [person.handle for person in (await find(here, "@caz@example.org")).people] == [
        "@caz@example.org"
    ]
    domain.profiles.clear()

    # Neither a claim nor the domain alone is enough here either.
    for account in (names("@alice@here.example.org"), names(BOB), None):
        domain.accounts = {"acct:caz@example.org": account} if account else {}
        assert await here.people.local_query("@caz@example.org") == "@caz@example.org"
        assert (await find(here, "@caz@example.org")).local_username is None
    # Nobody here claims it, so the local search asks nobody.
    there.network.calls.clear()
    assert await here.people.local_query("@dan@example.org") == "@dan@example.org"
    assert there.network.calls == []


async def test_what_can_be_claimed(here: Side) -> None:
    claim = here.sharing.short_handles.claim
    assert await claim(" Alice@EXAMPLE.org:443 ") == "@alice@example.org"
    assert await claim("@alice@p\u0159\u00edklad.example") == "@alice@xn--pklad-zsa96e.example"
    assert (await claim(None), await claim("  ")) == (None, None)
    for refused in (
        "alice",
        "@alice",
        "@al ice@example.org",
        "@alice@example.org/x",
        "@alice@HERE.example.org",
        "@\u0430lice@example.org",
        "@alice@example.org." + "x" * 300,
    ):
        with pytest.raises(FederationSharingError) as caught:
            await claim(refused)
        assert (caught.value.status, caught.value.code) == (422, "validation_error")
    await here.replica.set("mode", "off")
    with pytest.raises(FederationSharingError) as caught:
        await claim("@alice@example.org")
    assert caught.value.code == "federation_inactive"
    # Giving it up works also then.
    assert await claim("") is None


@both_databases
async def test_a_claim_fixes_the_username_and_is_announced(here: Side) -> None:
    async with here.factory() as session:
        await here.grants.create(
            session,
            owner_email=ALICE,
            resource=await here.add_project(ALICE),
            target_ref=await here.meet("zoe", B),
        )
        await session.commit()
    await add_person(here.factory, "carol@example.com", "carol")
    async with here.factory() as session:
        carol = await update_user(
            session, "carol@example.com", username="caz", short_handle="@caz@example.org"
        )
        assert carol is not None and carol.username_locked_at is not None
        assert (carol.username, carol.short_handle, carol.profile_version) == (
            "caz",
            "@caz@example.org",
            2,
        )
        await session.commit()
        with pytest.raises(UsernameError, match="no longer change"):
            await update_user(session, "carol@example.com", username="carol")
        await session.rollback()
    # Giving it up does not free the name: a domain may still point to it.
    await claims(here, "carol@example.com", None)
    async with here.factory() as session:
        with pytest.raises(UsernameError, match="no longer change"):
            await update_user(session, "carol@example.com", username="carol")
    # Who knows the person reads the profile again; being listed is no part of it.
    await claims(here, ALICE, "@alice@example.org")
    [announced] = [
        row for row in await here.replica.rows(FederationOutboxRow) if row.kind == "profile.updated"
    ]
    assert (announced.resource_id, announced.version) == ("alice", 2)
    async with here.factory() as session:
        listed = await update_user(session, ALICE, federation_listed=True)
        assert listed is not None and (listed.federation_listed, listed.profile_version) == (
            True,
            2,
        )


@both_databases
async def test_webfinger_names_only_who_may_be_found(here: Side) -> None:
    ask = here.sharing.short_handles.person_at
    for email, username, extra in (
        ("carol@example.com", "carol", {"federation_discoverable": False}),
        ("dan@example.com", "dan", {"is_active": False}),
        ("robot@example.com", "robot", {"role": "system"}),
        ("mallory@example.com", "mallory", {}),
    ):
        await add_person(here.factory, email, username, **extra)
    async with here.factory() as session:
        await session.execute(
            User.__table__.update()
            .where(User.username.in_(("carol", "dan", "robot")))
            .values(short_handle="@" + User.username + "@example.org")
        )
        await session.commit()
    assert str(await ask("acct:alice@here.example.org")) == "@alice@here.example.org"
    assert str(await ask("ACCT:Alice@HERE.example.org")) == "@alice@here.example.org"
    # Alice did not claim it, and mallory cannot do it in her place.
    await claims(here, "mallory@example.com", "@alice@example.org")
    assert await ask("acct:alice@example.org") is None
    await claims(here, ALICE, "@alice@example.org")
    assert str(await ask("acct:alice@example.org")) == "@alice@here.example.org"
    for name in ("carol", "dan", "robot", "nobody", "alice@x", "", "@alice", "alice\0"):
        for host in ("here.example.org", "example.org"):
            assert await ask(f"acct:{name}@{host}") is None, (name, host)
    for other in (
        "acct:alice@example.net",
        "acct:mallory@example.org",
        "alice@here.example.org",
        "https://here.example.org/alice",
        "",
    ):
        assert await ask(other) is None, other
    # Whoever asks fixes nobody's username by that.
    async with here.factory() as session:
        await session.execute(User.__table__.update().values(username_locked_at=None))
        await session.commit()
    await ask("acct:alice@here.example.org")
    async with here.factory() as session:
        assert set(await session.scalars(select(User.username_locked_at))) == {None}

    await here.replica.set("blocked_instances", [DOMAIN])
    assert await ask("acct:alice@example.org") is None
    assert await ask("acct:alice@here.example.org") is not None
    await here.replica.set("trusted_instances", [A, DOMAIN])
    await here.replica.set("blocked_instances", [])
    for mode in ("allowlist", "off"):
        await here.replica.set("mode", mode)
        for host in ("here.example.org", "example.org"):
            assert await ask(f"acct:alice@{host}") is None


async def test_a_person_learns_whether_their_short_handle_works(
    here: Side, there: Elsewhere, domain: Elsewhere
) -> None:
    check = here.sharing.short_handles.check

    async def state() -> str:
        result = await check(ALICE)
        assert result is not None
        return result.state

    assert await check(ALICE) is None
    assert domain.asked == []
    await claims(here, ALICE, "@alice@example.org")
    result = await check(ALICE)
    assert result is not None
    assert result.model_dump() == {
        "short_handle": "@alice@example.org",
        "state": "not_found",
        "points_to": None,
        "url": "https://example.org/.well-known/webfinger?resource=acct%3Aalice%40example.org",
        "answer": names("@alice@here.example.org"),
        "forward_to": "https://here.example.org/.well-known/webfinger",
    }
    domain.accounts["acct:alice@example.org"] = result.answer
    assert await state() == "works"
    domain.accounts["acct:alice@example.org"] = names(BOB)
    result = await check(ALICE)
    assert result is not None and (result.state, result.points_to) == ("elsewhere", BOB)
    silent(domain)
    assert await state() == "unreachable"

    async with here.factory() as session:
        await update_user(session, ALICE, federation_discoverable=False)
        await session.commit()
    there.network.calls.clear()
    assert await state() == "hidden"
    await here.replica.set("blocked_instances", [DOMAIN])
    assert await state() == "not_allowed"
    await here.replica.set("blocked_instances", [])
    await here.replica.set("mode", "allowlist")
    result = await check(ALICE)
    # Nobody can be forwarded to an instance that answers no strangers.
    assert result is not None and (result.state, result.forward_to) == ("not_allowed", None)
    assert there.network.calls == []
    await here.replica.set("mode", "off")
    with pytest.raises(FederationSharingError, match="off here"):
        await check(ALICE)


async def test_another_name_than_the_username_needs_the_domain_itself(
    here: Side, domain: Elsewhere
) -> None:
    await claims(here, ALICE, "@me@example.org")
    result = await here.sharing.short_handles.check(ALICE)
    assert result is not None and result.forward_to is None
    assert await here.sharing.short_handles.person_at("acct:me@example.org") is None
    domain.accounts["acct:me@example.org"] = result.answer
    again = await here.sharing.short_handles.check(ALICE)
    assert again is not None and again.state == "works"


async def test_a_profile_names_the_claim_but_never_one_on_this_instance(
    here: Side, cluster: Cluster
) -> None:
    await claims(here, ALICE, "@alice@example.org")
    served = await here.sharing.profiles.read("alice")
    assert served is not None and served.short_handle == "@alice@example.org"
    # As after this instance moved to a domain on which somebody had a short handle.
    async with here.factory() as session:
        await update_user(session, ALICE, short_handle="@bob@here.example.org")
        await session.commit()
    served = await here.sharing.profiles.read("alice")
    assert served is not None and served.short_handle is None
    async with here.factory() as session:
        await disable_user(session, ALICE, ALICE)
        await session.commit()
    assert await here.sharing.profiles.read("alice") is None
