"""Directories that trusted instances share: who is listed, and who finds them."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

from cognis.core.federation.access import SharedType
from cognis.core.federation.events import EventKind, ResourceType
from cognis.core.federation.identity import canonicalize_origin
from cognis.core.federation.intake import RemoteChange
from cognis.core.federation.transport import FederationResponse, FederationUnreachableError
from cognis.core.user_deletion import delete_user_data
from cognis.store.federation_models import (
    FederatedPrincipalRow,
    FederationDirectoryEntryRow,
    FederationGrantRow,
    FederationInstanceRow,
    FederationOutboxRow,
)
from cognis.store.models import Base, User
from cognis.store.queries import disable_user, enable_user, update_user
from tests.unit.federation_env import (
    ALICE,
    A,
    B,
    C,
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
    Elsewhere,
    Side,
    change,
    profile,
)

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
DIRECTORY = "/federation/v1/directory"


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
    async with database(backend, tmp_path, tables=tuple(Base.metadata.tables)) as db:
        opened = Cluster(db, config(monkeypatch, tmp_path), Network(), monkeypatch)
        yield opened
        await opened.close()


@pytest.fixture
async def here(cluster: Cluster, tmp_path: Path) -> Side:
    side = Side(await cluster.replica(), tmp_path)
    side.sharing.access.register(SharedType.PROJECT, PROJECT)
    await add_person(side.factory, ALICE, "alice", name="Alice Example")
    await side.replica.set("trusted_instances", [A])
    return side


class Listing(Elsewhere):
    """Another instance with a directory."""

    def __init__(self, network: Network, origin: Any = A) -> None:
        super().__init__(network, origin)
        self.pages: Any = None
        self.listed: dict[str, dict[str, Any]] = {}
        self.page_size = 2

    async def __call__(self, call: Call) -> Any:
        url = urlsplit(call.target)
        if url.path != DIRECTORY:
            return await super().__call__(call)
        assert (call.method, call.subject) == ("GET", "instance")
        after = parse_qs(url.query).get("after", [""])[0]
        if self.pages is not None:
            return self.pages(after)
        rest = sorted(name for name in self.listed if name > after)
        people = [self.listed[name] for name in rest[: self.page_size]]
        return answer(200, {"people": people, "more": len(rest) > self.page_size})

    def list(self, username: str, name: str, **extra: Any) -> None:
        host = self.origin.removeprefix("https://")
        self.listed[username] = {
            **profile(username, display_name=name, **extra),
            "handle": f"@{username}@{host}",
        }


@pytest.fixture
def there(cluster: Cluster) -> Listing:
    return Listing(cluster.network)


async def names(side: Side, query: str) -> list[str]:
    return [person.handle for person in (await side.people.search(query)).people]


async def copied(side: Side) -> dict[str, tuple[str, str | None]]:
    return {
        row.username: (row.display_name, row.bio)
        for row in await side.replica.rows(FederationDirectoryEntryRow)
    }


# --- The side that serves ---


async def served(side: Side, reader: Any = A, after: str | None = None) -> list[str] | None:
    page = await side.sharing.profiles.directory(reader, after)
    return None if page is None else [person.handle.split("@")[1] for person in page.people]


async def edit(side: Side, email: str, **changes: Any) -> None:
    async with side.factory() as session:
        await update_user(session, email, **changes)
        await session.commit()


@both_databases
async def test_only_who_agreed_is_listed_and_only_to_trusted_instances(here: Side) -> None:
    for name, extra in (
        ("bea", {"federation_listed": True, "name": "Bea\u202e\nExample", "bio": "Likes\ntea"}),
        # Being found by the exact handle is another choice than being listed.
        ("cid", {"federation_listed": True, "federation_discoverable": False}),
        ("dan", {"federation_listed": True, "is_active": False}),
        ("robot", {"federation_listed": True, "role": "system"}),
    ):
        await add_person(here.factory, f"{name}@example.com", name, **extra)
    await add_person(here.factory, "new@example.com", "", federation_listed=True)
    async with here.factory() as session:
        await session.execute(
            User.__table__.update().where(User.username == "").values(username=None)
        )
        await session.commit()
    assert await served(here) == ["bea", "cid"]
    page = await here.sharing.profiles.directory(A, None)
    assert page is not None and page.model_dump(mode="json")["people"][0] == {
        "handle": "@bea@here.example.org",
        "display_name": "Bea Example",
        "bio": "Likes tea",
        "avatar": False,
        "short_handle": None,
        "version": 1,
    }
    # Whom others know by the username keeps it. Nobody else is affected.
    async with here.factory() as session:
        fixed = await session.scalars(
            select(User.username).where(User.username_locked_at.is_not(None))
        )
        assert set(fixed) == {"bea", "cid"}

    # Trust decides, at once and also while everybody else may federate.
    assert await served(here, B) is None
    await here.replica.set("trusted_instances", [B])
    assert (await served(here, A), await served(here, B)) == (None, ["bea", "cid"])
    await here.replica.set("trusted_instances", [A])
    await here.replica.set("blocked_instances", [A])
    assert await served(here) is None
    await here.replica.set("blocked_instances", [])
    await here.replica.set("mode", "allowlist")
    assert await served(here) == ["bea", "cid"]
    await here.replica.set("mode", "off")
    assert await served(here) is None


@both_databases
async def test_who_leaves_is_not_served_any_more(here: Side) -> None:
    for name in ("bea", "cid", "dan"):
        await add_person(here.factory, f"{name}@example.com", name, federation_listed=True)
    assert await served(here) == ["bea", "cid", "dan"]
    await edit(here, "bea@example.com", federation_listed=False)
    async with here.factory() as session:
        await disable_user(session, "cid@example.com", ALICE)
        await disable_user(session, "dan@example.com", ALICE)
        await session.commit()
    assert await served(here) == []
    async with here.factory() as session:
        await enable_user(session, "cid@example.com")
        await delete_user_data(
            session, "dan@example.com", actor_email=ALICE, artifact_store=here.store
        )
        await session.commit()
    assert await served(here) == ["cid"]


@both_databases
async def test_a_long_directory_comes_in_pages(here: Side) -> None:
    async with here.factory() as session:
        session.add_all(
            User(
                email=f"p{number}@example.com",
                username=f"p{number:03}",
                role="user",
                federation_listed=True,
            )
            for number in range(250)
        )
        await session.commit()
    pages, after = [], None
    while True:
        page = await here.sharing.profiles.directory(A, after)
        assert page is not None
        pages.append([person.handle.split("@")[1] for person in page.people])
        if not page.more:
            break
        after = pages[-1][-1]
    assert [len(page) for page in pages] == [100, 100, 50]
    assert sum(pages, []) == [f"p{number:03}" for number in range(250)]
    assert await served(here, after="p249") == []
    for invalid in ("", "@p001", "P001", "p\0", "x" * 40):
        assert await served(here, after=invalid) is None


# --- The side that asks ---


@both_databases
async def test_listed_people_are_found_by_a_part_of_the_name_without_any_request(
    here: Side, there: Listing
) -> None:
    there.list("bea", "Bea Realtor")
    there.list("cid", "Cid 100% Real")
    there.list("dan", "Daniel")
    there.list("eve.real", "Somebody")
    await here.sharing.directories.refresh()
    assert [target for target, _ in there.asked] == [
        "GET directory",
        "GET directory?after=cid",
    ]
    there.network.calls.clear()
    assert await names(here, "REAL") == [
        "@bea@a.example.org",
        "@cid@a.example.org",
        "@eve.real@a.example.org",
    ]
    assert await names(here, "0% r") == ["@cid@a.example.org"]
    for query in ("re", "%%%", "___", "\0\0\0", "bea@", "nobody"):
        assert await names(here, query) == [], query
    [bea] = (await here.people.search("bea")).people
    assert (bea.display_name, bea.bio, bea.instance, bea.short_handle) == (
        "Bea Realtor",
        "Gardener",
        "a.example.org",
        None,
    )
    # Being found is no contact: nobody is asked, now or later, and nobody is told.
    await here.sharing.maintain()
    assert there.network.calls == []
    for table in (FederationGrantRow, FederationOutboxRow):
        assert await here.replica.rows(table) == []
    assert {row.fetched_at for row in await here.replica.rows(FederatedPrincipalRow)} == {None}


@both_databases
async def test_people_already_known_come_first_and_once(here: Side, there: Listing) -> None:
    there.list("ann", "Ann Real")
    there.list("bob", "Bob Real")
    there.profiles["bob"] = profile(display_name="Bob Really")
    [bob] = (await here.people.search("@bob@a.example.org")).people
    async with here.factory() as session:
        await here.grants.create(
            session,
            owner_email=ALICE,
            resource=await here.add_project(ALICE),
            target_ref=bob.target_ref,
        )
        await session.commit()
    await here.sharing.directories.refresh()
    found = (await here.people.search("real")).people
    assert [person.handle for person in found] == ["@bob@a.example.org", "@ann@a.example.org"]
    # What bob's own profile says wins over the older copy of the directory.
    assert found[0] == bob
    [only] = (await here.people.search("real", limit=1)).people
    assert only == bob


@both_databases
async def test_something_can_be_shared_with_somebody_who_was_found(
    here: Side, there: Listing
) -> None:
    there.list("bea", "Bea Example")
    await here.sharing.directories.refresh()
    there.network.calls.clear()
    [bea] = (await here.people.search("bea")).people
    async with here.factory() as session:
        await here.grants.create(
            session,
            owner_email=ALICE,
            resource=await here.add_project(ALICE),
            target_ref=bea.target_ref,
        )
        await session.commit()
    # Now her instance knows that somebody here deals with her, and is asked for the rest.
    there.profiles["bea"] = profile("bea", display_name="Bea Example", bio="New")
    await here.sharing.maintain()
    assert there.asked == [("GET profiles/bea", "instance")]
    person = await here.people.person(bea.target_ref)
    assert person is not None and person.bio == "New"
    # Also when she only agreed to be listed: her instance says no, and not every hour.
    there.profiles.clear()
    ids = await here.replica.know(A)
    await here.people.apply(
        RemoteChange(
            instance_id=ids[A],
            origin=A,
            kind=EventKind.PROFILE_UPDATED,
            resource_type=ResourceType.PROFILE,
            resource_id="bea",
            version=2,
            generation="",
            recipient_email=None,
            resource=None,
        )
    )
    there.network.calls.clear()
    await here.sharing.maintain()
    assert there.asked == []


async def test_a_listed_person_is_found_by_the_exact_handle_too(here: Side, there: Listing) -> None:
    there.list("bea", "Bea Example")
    await here.sharing.directories.refresh()
    result = await here.people.search("@bea@a.example.org")
    assert (result.lookup, [person.display_name for person in result.people]) == (
        "found",
        ["Bea Example"],
    )
    # The instance was asked for the handle, and there was no reason to ask for a short one.
    assert there.asked[-1] == ("GET profiles/bea", "instance")


@both_databases
async def test_a_listed_person_is_not_taken_for_who_has_the_name_as_a_short_handle(
    here: Side, there: Listing
) -> None:
    """The domain gave zoe the name once. Now it is an instance that lists its own bea."""
    name, zoe = "@bea@a.example.org", "@zoe@b.example.org"
    other = Elsewhere(there.network, B)
    other.profiles["zoe"] = {**profile("zoe", short_handle=name), "handle": zoe}
    to_zoe = {
        "subject": "acct:zoe@b.example.org",
        "links": [{"rel": "https://cognis.run/ns/federation", "href": B}],
    }
    there.accounts["acct:bea@a.example.org"] = to_zoe
    [known] = (await here.people.search(name)).people
    assert (known.handle, known.short_handle) == (zoe, name)
    async with here.factory() as session:
        await here.grants.create(
            session,
            owner_email=ALICE,
            resource=await here.add_project(ALICE),
            target_ref=known.target_ref,
        )
        await session.commit()

    there.list("bea", "Bea Example")
    await here.sharing.directories.refresh()
    [found] = (await here.people.search(name)).people
    assert (found.handle, found.display_name) == (name, "Bea Example")
    person = await here.people.person(known.target_ref)
    assert person is not None and person.short_handle is None
    # Also when zoe's profile is read again and an old file on the domain still names her.
    [again] = (await here.people.search(zoe)).people
    assert (again.handle, again.short_handle) == (zoe, None)

    # The same for a colleague here who claims the name.
    async with here.factory() as session:
        await update_user(session, ALICE, short_handle=name)
        await session.commit()
    there.accounts["acct:bea@a.example.org"] = {
        "subject": "acct:alice@here.example.org",
        "links": [{"rel": "https://cognis.run/ns/federation", "href": "https://here.example.org"}],
    }
    assert await here.people.local_query(name) == name
    there.listed.clear()
    await here.sharing.directories.refresh()
    assert await here.people.local_query(name) == "@alice"


@both_databases
async def test_a_name_that_left_the_directory_stays_with_its_new_holder(
    here: Side, there: Listing, clock: Clock
) -> None:
    """Bea was still listed when a slow lookup of zoe began, and not any more when it ended."""
    name, zoe = "@bea@a.example.org", "@zoe@b.example.org"
    there.list("bea", "Bea Example")
    await here.sharing.directories.refresh()
    there.accounts["acct:bea@a.example.org"] = {
        "subject": "acct:zoe@b.example.org",
        "links": [{"rel": "https://cognis.run/ns/federation", "href": B}],
    }
    other = Elsewhere(there.network, B)
    other.profiles["zoe"] = {**profile("zoe", short_handle=name, avatar=True), "handle": zoe}
    other.avatars["zoe"] = b"no image"
    late, arrived = asyncio.Event(), asyncio.Event()

    async def slow_avatar(call: Call) -> Any:
        if call.target.endswith("/avatar"):
            arrived.set()
            await late.wait()
        return await other(call)

    there.network.instances[B] = slow_avatar
    slow = asyncio.create_task(here.people.search(zoe))
    await arrived.wait()
    clock.advance(seconds=5)
    there.listed.clear()
    await here.sharing.directories.refresh()
    there.network.instances[B] = other
    [found] = (await here.people.search(zoe)).people
    assert found.short_handle == name
    clock.advance(seconds=5)
    late.set()
    await slow
    person = await here.people.person(found.target_ref)
    assert person is not None and person.short_handle == name


@both_databases
async def test_everybody_who_was_only_found_is_forgotten(
    here: Side, there: Listing, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cognis.core.federation.people._REMOVAL_BATCH", 3)
    for number in range(10):
        there.list(f"p{number}", "Somebody")
    await here.sharing.directories.refresh()
    assert len(await names(here, "somebody")) == 10
    clock.advance(hours=25)
    # One round is enough, or a directory that changes often would leave ever more of them.
    await here.sharing.maintain()
    assert await here.replica.rows(FederatedPrincipalRow) == []


@both_databases
async def test_who_left_disappears_here_with_the_next_read(
    here: Side, there: Listing, clock: Clock
) -> None:
    there.list("bea", "Bea Example")
    there.list("cid", "Cid Example")
    await here.sharing.directories.refresh()
    assert len(await names(here, "example")) == 2
    del there.listed["bea"]
    there.list("cid", "Cid Sample")
    clock.advance(hours=1)
    await here.sharing.directories.refresh()
    assert (await names(here, "example"), await names(here, "sample")) == (
        [],
        ["@cid@a.example.org"],
    )
    assert await copied(here) == {"cid": ("Cid Sample", "Gardener")}
    # Her name does not outlast it in what the search left behind either.
    clock.advance(hours=25)
    await here.sharing.maintain()
    assert "Bea Example" not in {
        row.display_name for row in await here.replica.rows(FederatedPrincipalRow)
    }


@both_databases
async def test_a_copy_of_an_instance_that_is_down_lasts_a_day(
    here: Side, there: Listing, clock: Clock
) -> None:
    there.list("bea", "Bea Example")
    await here.sharing.directories.refresh()

    async def down(call: Call) -> FederationResponse:
        raise FederationUnreachableError

    there.network.instances[A] = down
    clock.advance(hours=23)
    await here.sharing.directories.refresh()
    assert await names(here, "bea") == ["@bea@a.example.org"]
    # It counts no longer even if nobody could clean up.
    clock.advance(hours=1)
    assert await names(here, "bea") == []
    await here.sharing.directories.refresh()
    assert await copied(here) == {}
    assert (await here.replica.rows(FederationInstanceRow))[0].directory_read_at is None


@both_databases
@pytest.mark.parametrize("ended", ["untrusted", "blocked", "off", "refused", "gone"])
async def test_ended_trust_removes_the_copy(here: Side, there: Listing, ended: str) -> None:
    there.list("bea", "Bea Example")
    await here.sharing.directories.refresh()
    there.network.calls.clear()
    at_once = True
    if ended == "untrusted":
        await here.replica.set("trusted_instances", [B])
    elif ended == "blocked":
        await here.replica.set("blocked_instances", [A])
    elif ended == "off":
        await here.replica.set("mode", "off")
    else:
        there.pages = lambda after: answer(401 if ended == "refused" else 404)
        at_once = False
    if at_once:
        assert await names(here, "bea") == []
    await here.sharing.directories.refresh()
    assert await names(here, "bea") == []
    assert await copied(here) == {}
    # Who is not trusted is not asked, and nobody is while federation is off.
    assert len(there.asked) == (0 if at_once else 1)


async def test_nobody_is_asked_without_trust(here: Side, cluster: Cluster) -> None:
    await here.replica.set("trusted_instances", [])
    await here.replica.know(A, B, C)
    await here.sharing.directories.refresh()
    await here.replica.set("trusted_instances", [A, B])
    await here.replica.set("blocked_instances", [B])
    await here.replica.set("mode", "off")
    await here.sharing.directories.refresh()
    assert cluster.network.calls == []


@both_databases
@pytest.mark.parametrize("pages", [1, 2])
async def test_trust_that_ends_during_a_read_wins(here: Side, there: Listing, pages: int) -> None:
    there.page_size = 1
    for name in ("bea", "cid")[:pages]:
        there.list(name, "Somebody")

    async def untrusted_meanwhile(call: Call) -> Any:
        await here.replica.set("trusted_instances", [])
        return await there(call)

    there.network.instances[A] = untrusted_meanwhile
    await here.sharing.directories.refresh()
    assert await copied(here) == {}
    # Nor is anybody asked who is not trusted any more.
    assert len(there.network.calls) == 1


@both_databases
async def test_two_controllers_that_read_at_once_leave_one_copy(
    here: Side, there: Listing, cluster: Cluster, tmp_path: Path
) -> None:
    second = Side(await cluster.replica(), tmp_path)
    for number in range(30):
        there.list(f"p{number:02}", f"Person {number}")
    there.page_size = 100
    await asyncio.gather(
        *(side.sharing.directories.refresh() for side in (here, second) for _ in range(3))
    )
    assert len(await copied(here)) == 30
    # Two searches that find the same new people do not get in each other's way.
    results = await asyncio.gather(
        *(names(side, "person") for side in (here, second) for _ in range(4))
    )
    assert {len(result) for result in results} == {20}
    assert await here.replica.count(FederatedPrincipalRow) == 20


# --- What a hostile directory can do ---


def listed(username: str = "bea", **overrides: Any) -> dict[str, Any]:
    return {"people": [profile(username, **overrides)], "more": False}


BAD_PAGES: dict[str, Any] = {
    "somebody_elsewhere": listed(handle="@bea@b.example.org"),
    "somebody_here": listed(handle="@alice@here.example.org"),
    "no_username": listed(handle="@@a.example.org"),
    "markup_username": listed(handle="@<b>@a.example.org"),
    "twice": {"people": [profile("bea"), profile("bea")], "more": False},
    "not_a_list": {"people": {"bea": profile("bea")}, "more": False},
    "without_more": {"people": [profile("bea")]},
    "too_many": {"people": [profile(f"p{number}") for number in range(101)], "more": False},
    "empty_but_more": {"people": [], "more": True},
    "long_name": listed(display_name="x" * 401),
    "too_large": listed(bio="x" * 600_000),
    "html": b"<html></html>",
    "error": None,
}


@pytest.mark.parametrize("kind", BAD_PAGES)
async def test_an_unusable_directory_changes_nothing(here: Side, there: Listing, kind: str) -> None:
    there.list("zoe", "Zoe Example")
    await here.sharing.directories.refresh()
    page = BAD_PAGES[kind]
    there.pages = lambda after: answer(503) if page is None else answer(200, page)
    there.network.calls.clear()
    await here.sharing.directories.refresh()
    assert await copied(here) == {"zoe": ("Zoe Example", "Gardener")}
    assert len(there.network.calls) == 1


async def test_a_directory_that_repeats_itself_ends(here: Side, there: Listing) -> None:
    there.pages = lambda after: answer(200, {"people": [profile("bea")], "more": True})
    await here.sharing.directories.refresh()
    assert (len(there.network.calls), await copied(here)) == (2, {})


async def test_a_slow_directory_does_not_hold_up_the_others(
    here: Side, there: Listing, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cognis.core.federation.directory._CONCURRENT_READS", 1)
    monkeypatch.setattr("cognis.core.federation.directory._READ_TIMEOUT_SECONDS", 0.2)
    slow = [canonicalize_origin(f"https://slow{number}.example.org") for number in range(3)]

    async def one_by_one(call: Call) -> FederationResponse:
        # Each answer is fast enough for one request, but there is always another one.
        await asyncio.sleep(0.01)
        number = int(parse_qs(urlsplit(call.target).query).get("after", ["p0"])[0][1:]) + 1
        host = call.origin.removeprefix("https://")
        person = {**profile(f"p{number}"), "handle": f"@p{number}@{host}"}
        return answer(200, {"people": [person], "more": True})

    for origin in slow:
        there.network.instances[origin] = one_by_one
    there.list("bea", "Bea Example")
    await here.replica.set("trusted_instances", [*slow, A])
    async with asyncio.timeout(5):
        await here.sharing.directories.refresh()
    # A directory that was read only in part is not used.
    assert await copied(here) == {"bea": ("Bea Example", "Gardener")}


async def test_what_a_directory_says_is_cleaned(here: Side, there: Listing) -> None:
    there.list(
        "bea",
        "\u202eA\u0000d\u2066m\u200bin\n<img src=x>\ue000" + "y" * 300,
        bio="line one\r\nline\u2029two" + "z" * 1000,
        short_handle="@admin@here.example.org",
    )
    there.list("cid", "\u202e\u200d \u2800")
    await here.sharing.directories.refresh()
    [bea] = (await here.people.search("bea")).people
    assert bea.display_name.startswith("A dmin <img src=x>yyy") and len(bea.display_name) == 120
    assert bea.bio is not None and bea.bio.startswith("line one line twozz")
    assert len(bea.bio) == 280
    # A claim in a directory is not a name that anybody checked.
    assert bea.short_handle is None
    [cid] = (await here.people.search("cid")).people
    assert cid.display_name == "cid"


@both_databases
async def test_a_copy_is_limited(
    here: Side, there: Listing, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cognis.core.federation.directory.MAX_LISTED_PEOPLE", 5)

    def endless(after: str) -> FederationResponse:
        start = int(after.removeprefix("p") or 0) + 1 if after else 0
        people = [profile(f"p{number:06}") for number in range(start, start + 3)]
        return answer(200, {"people": people, "more": True})

    there.pages = endless
    await here.sharing.directories.refresh()
    assert sorted(await copied(here)) == [f"p{number:06}" for number in range(5)]
    assert len(there.network.calls) == 2


@both_databases
async def test_a_directory_does_not_show_who_got_a_share(
    here: Side, there: Listing, clock: Clock
) -> None:
    """Bea is listed and her share waits here. Cid is only listed. Neither may be asked."""
    for name in ("bea", "cid"):
        there.list(name, f"{name} Example")
        there.profiles[name] = profile(name)
    await here.replica.set("mode", "open")
    await here.sharing.directories.refresh()
    # From a trusted instance it is accepted at once, but nobody looked at it.
    await here.deliver(await change(here, "g-1", owner_handle="@bea@a.example.org"))
    await names(here, "example")
    ids = await here.replica.know(A)
    there.network.calls.clear()
    for _ in range(3):
        clock.advance(hours=25)
        await here.sharing.maintain()
        await names(here, "example")
        for name in ("bea", "cid"):
            await here.people.apply(
                RemoteChange(
                    instance_id=ids[A],
                    origin=A,
                    kind=EventKind.PROFILE_UPDATED,
                    resource_type=ResourceType.PROFILE,
                    resource_id=name,
                    version=9,
                    generation="",
                    recipient_email=None,
                    resource=None,
                )
            )
    assert there.asked == []


async def test_searching_a_directory_does_not_keep_a_profile_current(
    here: Side, there: Listing, clock: Clock
) -> None:
    """Bob was looked up once. That his name comes up in searches is no use of his profile."""
    there.list("bob", "Bob Real")
    there.profiles["bob"] = profile(display_name="Bob Real")
    await here.people.search("@bob@a.example.org")
    for day in range(1, 34):
        clock.advance(days=1, seconds=1)
        await here.sharing.directories.refresh()
        assert await names(here, "real") == ["@bob@a.example.org"]
        there.network.calls.clear()
        await here.sharing.maintain()
        # After 30 days without use nobody asks for the profile any more.
        assert there.asked == ([("GET profiles/bob", "instance")] if day < 30 else []), day


@both_databases
async def test_a_copy_keeps_its_instance(here: Side, there: Listing, clock: Clock) -> None:
    there.list("bea", "Bea Example")
    await here.sharing.directories.refresh()
    clock.advance(days=31)
    assert await here.replica.service.instances.remove_forgotten() == 0
    await here.sharing.directories.refresh()
    assert await names(here, "bea") == ["@bea@a.example.org"]
    assert len(await copied(here)) == 1
