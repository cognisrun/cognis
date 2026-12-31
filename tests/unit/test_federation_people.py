"""People on other instances: what they learn about people here, and the other way round."""

from __future__ import annotations

import asyncio
import struct
import zlib
from collections.abc import AsyncIterator
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from sqlalchemy import select

from cognis.core.federation.access import SharedType
from cognis.core.federation.events import EventKind, ResourceType
from cognis.core.federation.intake import RemoteChange
from cognis.core.project_management import ProjectManagementError, ProjectManagementService
from cognis.models.tool import ExecutorHandle
from cognis.store.federation_models import (
    FederatedPrincipalRow,
    FederationOutboxRow,
)
from cognis.store.models import Base, User
from cognis.store.queries import create_agent, create_channel_account, update_user
from cognis.store.usernames import RemotePersonError, person_email
from cognis.tools.builtin.channels import build_channel_tool_handlers
from cognis.tools.registry import ToolExecutionContext
from tests.unit.federation_env import (
    ALICE,
    A,
    B,
    C,
    Clock,
    Cluster,
    Network,
    add_person,
    config,
    database,
    unreachable,
)
from tests.unit.federation_sharing_env import (
    PROJECT,
    TABLES,
    Elsewhere,
    Side,
    change,
    profile,
)

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
BOB = "@bob@a.example.org"


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    return Clock(monkeypatch)


@pytest.fixture
def backend() -> str:
    """Questions about pictures and answers do not depend on the database."""
    return "sqlite"


@pytest.fixture
def tables() -> tuple[str, ...]:
    return TABLES


@pytest.fixture
async def cluster(
    backend: str,
    tables: tuple[str, ...],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock: Clock,
) -> AsyncIterator[Cluster]:
    async with database(backend, tmp_path, tables=tables) as db:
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
    return Elsewhere(cluster.network)


def picture(size: tuple[int, int] = (900, 600), kind: str = "PNG", **options: Any) -> bytes:
    output = BytesIO()
    Image.new("RGB", size, "teal").save(output, kind, **options)
    return output.getvalue()


async def stored(side: Side) -> list[FederatedPrincipalRow]:
    return list(await side.replica.rows(FederatedPrincipalRow))


async def find(side: Side, query: str) -> Any:
    return await side.people.search(query)


# --- What others learn about people here ---


@both_databases
async def test_a_profile_is_served_only_for_people_who_may_be_found(here: Side) -> None:
    async with here.factory() as session:
        await update_user(session, ALICE, name="Alice\u202e\nExample", bio="Likes\n\u0007tea")
        await session.commit()
    for name, extra in (
        ("hidden", {"federation_discoverable": False}),
        ("gone", {"is_active": False}),
        ("robot", {"role": "system"}),
    ):
        await add_person(here.factory, f"{name}@example.com", name, **extra)
    served = await here.sharing.profiles.read("alice")
    assert served is not None
    assert served.model_dump(mode="json") == {
        "handle": "@alice@here.example.org",
        "display_name": "Alice Example",
        "bio": "Likes tea",
        "avatar": False,
        "short_handle": None,
        "version": 2,
    }
    for name in ("hidden", "gone", "robot", "nobody", "Alice", "al\x00ice", "alice@example.com"):
        assert await here.sharing.profiles.read(name) is None
        assert await here.sharing.profiles.read_avatar(name) is None
    # Being seen elsewhere fixes the name, and only then.
    async with here.factory() as session:
        locked = await session.execute(select(User.username, User.username_locked_at))
        assert {name for name, at in locked.tuples() if at is not None} == {"alice"}


async def test_an_avatar_leaves_without_what_else_its_file_holds(here: Side) -> None:
    notes = PngInfo()
    notes.add_text("Comment", "taken at 1 Example Street")
    image_id = here.store.generate_id("img")
    await here.store.async_save(
        "avatars", image_id, "image", picture(pnginfo=notes), "image/png", owner_email=ALICE
    )
    async with here.factory() as session:
        await update_user(session, ALICE, avatar_image_id=image_id)
        await session.commit()
    served = await here.sharing.profiles.read_avatar("alice")
    assert served is not None and b"Example Street" not in served
    with Image.open(BytesIO(served)) as image:
        assert (image.format, image.size) == ("WEBP", (512, 341))
    # Somebody else's picture that is only linked is not hers to show.
    await add_person(here.factory, "carol@example.com", "carol", avatar_image_id=image_id)
    assert await here.sharing.profiles.read_avatar("carol") is None


@both_databases
async def test_a_changed_profile_is_announced_to_instances_that_know_the_person(
    here: Side, there: Elsewhere
) -> None:
    async def edit(**changes: Any) -> list[tuple[str, int]]:
        async with here.factory() as session:
            await session.execute(FederationOutboxRow.__table__.delete())
            await update_user(session, ALICE, **changes)
            await session.commit()
        ids = await here.replica.know(A, B, C)
        names = {instance_id: origin for origin, instance_id in ids.items()}
        rows = await here.replica.rows(FederationOutboxRow)
        assert {row.kind for row in rows} <= {"profile.updated"}
        assert {row.resource_id for row in rows} <= {"alice"}
        return sorted((names[row.instance_id], row.version) for row in rows)

    assert await edit(bio="First") == []
    # B holds a grant of alice's. Something from A and from C waits for her.
    async with here.factory() as session:
        await here.grants.create(
            session,
            owner_email=ALICE,
            resource=await here.add_project(ALICE),
            target_ref=await here.meet("zoe", B),
        )
        await session.commit()
    waiting = await here.deliver(await change(here, "g-1"))
    await here.replica.set("trusted_instances", [C])
    await here.deliver(await change(here, "g-2", origin=C))
    # Neither may learn from an event that alice exists before she reacts.
    assert await edit(bio="Second") == [(B, 3)]
    await here.incoming.accept(ALICE, str(waiting))
    assert await edit(bio="Third") == [(A, 4), (B, 4)]
    assert await edit(bio="Third") == []
    await here.incoming.decline(ALICE, str(waiting))
    assert await edit(name="Alice") == [(B, 5)]


# --- What is kept about others ---


@both_databases
async def test_an_exact_handle_is_looked_up_and_remembered(here: Side, there: Elsewhere) -> None:
    there.profiles["bob"] = profile(avatar=True)
    there.avatars["bob"] = picture()
    found = await find(here, "Bob@A.example.org")
    assert found.lookup == "found"
    [bob] = found.people
    assert (bob.handle, bob.display_name, bob.instance, bob.bio) == (
        BOB,
        "Bob Example",
        "a.example.org",
        "Gardener",
    )
    [row] = await stored(here)
    assert bob.target_ref == row.principal_id
    assert there.signed == [
        ("GET profiles/bob", "instance"),
        ("GET profiles/bob/avatar", "instance"),
    ]
    content, mime = await here.store.async_load("avatars", str(row.avatar_image_id), "image")
    with Image.open(BytesIO(content)) as image:
        assert (mime, image.format, max(image.size)) == ("image/webp", "WEBP", 512)

    # The same version again needs no picture, a new one replaces it.
    await find(here, BOB)
    assert len(there.signed) == 3
    there.profiles["bob"] = profile(avatar=True, version=2, display_name="Robert")
    [bob] = (await find(here, BOB)).people
    assert bob.display_name == "Robert"
    [row_now] = await stored(here)
    assert (row_now.principal_id, row_now.profile_version) == (row.principal_id, 2)
    assert row_now.avatar_image_id != row.avatar_image_id
    assert not await here.store.async_exists("avatars", str(row.avatar_image_id), "image")
    # An older answer, from a cache or a slower request, changes nothing.
    there.profiles["bob"] = profile(display_name="Old")
    [bob] = (await find(here, BOB)).people
    assert bob.display_name == "Robert"

    assert (await find(here, "@nobody@a.example.org")).lookup == "not_found"
    there.network.instances[A] = unreachable
    assert (await find(here, "@zoe@a.example.org")).model_dump() == {
        "people": [],
        "lookup": "unreachable",
        "local_username": None,
    }
    assert len(await stored(here)) == 1


async def test_what_a_hostile_profile_says_is_cleaned(here: Side, there: Elsewhere) -> None:
    there.profiles["bob"] = profile(
        display_name="\u202eA\u0000d\u2066m\u200bi\ufeffn\n\n\u3164 <img src=x>\ue000" + "y" * 300,
        bio="line one\r\nline\u2029two \U000e0041" + "z" * 1000,
    )
    [bob] = (await find(here, BOB)).people
    assert bob.display_name.startswith("A dmin <img src=x>yyy") and len(bob.display_name) == 120
    assert bob.bio is not None
    assert bob.bio.startswith("line one line two zzz") and len(bob.bio) == 280
    # A name of nothing visible is no name.
    there.profiles["bob"] = profile(display_name="\u202e\u200d \u2800", version=2)
    [bob] = (await find(here, BOB)).people
    assert bob.display_name == "bob"


@pytest.mark.parametrize(
    "answer",
    [
        profile("mallory"),
        {**profile(), "handle": "@bob@here.example.org"},
        profile(display_name="x" * 401),
        profile(version=-1),
        profile(version=2**63),
        profile(avatar="https://127.0.0.1/x.png"),
        profile(display_name=None),
        profile(bio="x" * 20_000),
        {},
    ],
)
async def test_an_unusable_profile_is_not_kept(
    here: Side, there: Elsewhere, answer: dict[str, Any]
) -> None:
    there.profiles["bob"] = answer
    assert (await find(here, BOB)).model_dump() == {
        "people": [],
        "lookup": "unreachable",
        "local_username": None,
    }
    assert await stored(here) == []


def _png_of(width: int, height: int) -> bytes:
    """A tiny file that decodes to a gigantic picture."""

    def chunk(name: bytes, data: bytes) -> bytes:
        checksum = zlib.crc32(name + data)
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", checksum)

    header = struct.pack(">IIBBBBB", width, height, 1, 0, 0, 0, 0)
    rows = zlib.compress(b"\0" * (width // 8 + 1) * min(height, 5000))
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", rows) + chunk(b"IEND", b"")
    )


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"<html><script>alert(1)</script></html>",
        b'<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>',
        picture(kind="GIF"),
        picture()[:200],
        _png_of(100_000, 100_000),
        _png_of(5_000, 5_000),
        picture() + b"\0" * (2 * 1024 * 1024),
    ],
    ids=["empty", "html", "svg", "gif", "cut", "bomb", "large", "oversized"],
)
async def test_an_unusable_avatar_is_left_out(here: Side, there: Elsewhere, content: bytes) -> None:
    there.profiles["bob"] = profile(avatar=True)
    there.avatars["bob"] = content
    [bob] = (await find(here, BOB)).people
    assert (bob.display_name, bob.avatar_url) == ("Bob Example", None)
    # It is tried again, without a new version, once the other side repaired it.
    there.avatars["bob"] = picture(kind="JPEG")
    [bob] = (await find(here, BOB)).people
    assert bob.avatar_url is not None


@both_databases
async def test_profile_events_are_followed_only_for_people_somebody_chose(
    here: Side, there: Elsewhere, clock: Clock
) -> None:
    ids = await here.replica.know(A)

    async def announce(version: int) -> None:
        await here.people.apply(
            RemoteChange(
                instance_id=ids[A],
                origin=A,
                kind=EventKind.PROFILE_UPDATED,
                resource_type=ResourceType.PROFILE,
                resource_id="bob",
                version=version,
                generation="",
                recipient_email=None,
                resource=None,
            )
        )

    there.profiles["bob"] = profile(version=5)
    await announce(5)
    item_id = await here.deliver(await change(here, "g-1"))
    # A request now would tell A that its share reached somebody.
    await announce(5)
    clock.advance(days=2)
    assert await here.people.refresh_due() == 0
    assert there.asked == []
    await here.incoming.accept(ALICE, str(item_id))
    assert there.asked == [("GET profiles/bob", "instance")]
    await announce(5)
    assert len(there.asked) == 1
    there.profiles["bob"] = profile(version=6, display_name="Robert")
    await announce(6)
    assert (await stored(here))[0].display_name == "Robert"

    # Lost events: once a day, as long as somebody deals with the person.
    there.network.calls.clear()
    assert await here.people.refresh_due() == 0
    clock.advance(hours=25)
    assert (await here.people.refresh_due(), await here.people.refresh_due()) == (1, 0)
    there.profiles.clear()
    clock.advance(hours=25)
    await here.people.refresh_due()
    assert await here.people.refresh_due() == 0
    # What is known stays, because it labels the item.
    assert (await stored(here))[0].display_name == "Robert"
    # Until nobody uses what they shared for a month.
    there.profiles["bob"] = profile(version=7)
    clock.advance(days=20)
    await here.incoming.open(ALICE, str(item_id))
    clock.advance(days=20)
    assert await here.people.refresh_due() == 1
    clock.advance(days=31)
    there.network.calls.clear()
    assert (await here.people.refresh_due(), there.asked) == (0, [])


@both_databases
async def test_a_waiting_share_does_not_keep_a_forgotten_profile_current(
    here: Side, there: Elsewhere, clock: Clock
) -> None:
    """Somebody looked bob up long ago. Only a share that arrived keeps his row."""
    there.profiles["bob"] = profile()
    await find(here, BOB)
    clock.advance(days=20)
    item_id = str(await here.deliver(await change(here, "g-1")))
    clock.advance(days=20)
    there.network.calls.clear()
    ids = await here.replica.know(A)

    async def bob_changes(version: int) -> list[tuple[str, str]]:
        there.profiles["bob"] = profile(version=version)
        there.network.calls.clear()
        await here.sharing.maintain()
        await here.people.apply(
            RemoteChange(
                instance_id=ids[A],
                origin=A,
                kind=EventKind.PROFILE_UPDATED,
                resource_type=ResourceType.PROFILE,
                resource_id="bob",
                version=version,
                generation="",
                recipient_email=None,
                resource=None,
            )
        )
        return there.asked

    assert len(await stored(here)) == 1
    assert await bob_changes(2) == []
    await here.incoming.accept(ALICE, item_id)
    assert await bob_changes(3) == [("GET profiles/bob", "instance")]
    # Who shares with somebody here keeps a current name, however rarely it is used.
    clock.advance(days=40)
    assert await bob_changes(4) == [("GET profiles/bob", "instance")]
    await here.incoming.decline(ALICE, item_id)
    assert await bob_changes(5) == []


@both_databases
async def test_what_waits_or_is_blocked_changes_no_later_request(
    here: Side, there: Elsewhere, clock: Clock
) -> None:
    """All three were looked up long ago. One's share waits, one is blocked, one did nothing."""
    names = ("bob", "ben", "zoe")
    for name in names:
        there.profiles[name] = profile(name, avatar=True)
        there.avatars[name] = picture()
        await find(here, f"@{name}@a.example.org")
    pictures = [str(row.avatar_image_id) for row in await stored(here)]
    clock.advance(days=20)
    assert await here.deliver(await change(here, "g-1")) is not None
    clock.advance(days=11)
    await here.incoming.block(ALICE, "@ben@a.example.org")
    there.network.calls.clear()
    await here.sharing.maintain()
    assert there.asked == []
    assert {(row.username, row.display_name, row.bio) for row in await stored(here)} == {
        ("bob", "Bob Example", None),
        ("ben", "Bob Example", None),
    }
    for image_id in pictures:
        assert not await here.store.async_exists("avatars", image_id, "image")
    # Nobody may find them now, and a lookup that fails is remembered for none of them.
    served, there.profiles = there.profiles, {}
    for name in names:
        assert (await find(here, f"@{name}@a.example.org")).lookup == "not_found"
    there.profiles = served
    there.network.calls.clear()
    ids = await here.replica.know(A)
    for name in names:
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
    clock.advance(days=2)
    await here.people.refresh_due()
    assert there.asked == []
    for name in names:
        there.network.calls.clear()
        [found] = (await find(here, f"@{name}@a.example.org")).people
        assert found.avatar_url is not None
        assert there.signed == [
            (f"GET profiles/{name}", "instance"),
            (f"GET profiles/{name}/avatar", "instance"),
        ]


@both_databases
async def test_a_read_nobody_asked_for_brings_no_forgotten_profile_back(
    here: Side, there: Elsewhere, clock: Clock
) -> None:
    """Bob's row stays, because his share waits. Zoe's is deleted. Neither may show."""
    names = ("bob", "zoe")
    for name in names:
        there.profiles[name] = profile(name)
        await find(here, f"@{name}@a.example.org")
    await here.deliver(await change(here, "g-1"))
    clock.advance(days=31)
    ids = await here.replica.know(A)

    async def forgets_meanwhile(call: Any) -> Any:
        await here.people.forget()
        return await there(call)

    there.network.instances[A] = forgets_meanwhile
    for name in names:
        there.profiles[name] = profile(name, version=2)
    await asyncio.gather(
        *(
            here.people.apply(
                RemoteChange(
                    instance_id=ids[A],
                    origin=A,
                    kind=EventKind.PROFILE_UPDATED,
                    resource_type=ResourceType.PROFILE,
                    resource_id=name,
                    version=2,
                    generation="",
                    recipient_email=None,
                    resource=None,
                )
            )
            for name in names
        )
    )
    assert [(row.username, row.fetched_at) for row in await stored(here)] == [("bob", None)]


@both_databases
async def test_a_failed_lookup_leaves_a_sender_as_unknown_as_before(
    here: Side, there: Elsewhere, clock: Clock
) -> None:
    await here.deliver(await change(here, "g-1"))
    assert (await find(here, BOB)).lookup == "not_found"
    there.network.calls.clear()
    clock.advance(days=2)
    assert await here.people.refresh_due() == 0
    assert there.asked == []


@both_databases
async def test_an_instance_that_is_down_costs_one_request_a_round(
    here: Side, there: Elsewhere, clock: Clock
) -> None:
    for name in ("ann", "ben", "cid"):
        there.profiles[name] = profile(name)
        await find(here, f"@{name}@a.example.org")
    clock.advance(days=2)
    there.network.calls.clear()
    there.network.instances[A] = unreachable
    assert await here.people.refresh_due() == 0
    # And nothing more until the next day, so it never holds up people elsewhere.
    assert await here.people.refresh_due() == 0
    assert len(there.network.calls) == 1
    clock.advance(hours=25)
    there.network.instances[A] = there
    assert await here.people.refresh_due() == 3


@both_databases
async def test_people_nobody_deals_with_are_not_refreshed_for_ever(
    here: Side, there: Elsewhere, clock: Clock
) -> None:
    there.profiles["bob"] = profile()
    await find(here, BOB)
    refreshed = 0
    for _ in range(40):
        clock.advance(hours=25)
        refreshed += await here.people.refresh_due()
        await here.sharing.maintain()
    # Refreshing is not using. After 30 days the person is forgotten.
    assert 27 <= refreshed <= 29
    assert await stored(here) == []


@both_databases
async def test_people_of_blocked_instances_do_not_take_the_places_of_others(
    here: Side, there: Elsewhere, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cognis.core.federation.people._REFRESH_BATCH", 1)
    there.profiles["bob"] = profile()
    await find(here, BOB)
    clock.advance(minutes=1)
    other = Elsewhere(there.network, B)
    other.profiles["zoe"] = {**profile("zoe"), "handle": "@zoe@b.example.org"}
    await find(here, "@zoe@b.example.org")
    await here.replica.set("blocked_instances", [A])
    clock.advance(days=2)
    there.network.calls.clear()
    assert await here.people.refresh_due() == 1
    assert (there.asked, other.asked) == ([], [("GET profiles/zoe", "instance")])


# --- Search ---


@both_databases
async def test_known_people_are_found_by_a_part_of_their_name(here: Side, there: Elsewhere) -> None:
    there.profiles["bob"] = profile(display_name="Bob 100% Real")
    there.profiles["zoe"] = profile("zoe", display_name="Zoe Realtor")
    [bob], [zoe] = [(await find(here, f"@{name}@a.example.org")).people for name in ("bob", "zoe")]
    # Being looked up by somebody makes nobody part of everybody's searches.
    assert (await find(here, "real")).people == []
    async with here.factory() as session:
        await here.grants.create(
            session,
            owner_email=ALICE,
            resource=await here.add_project(ALICE),
            target_ref=bob.target_ref,
        )
        await session.commit()
    # Nor does sending something under a well-chosen name, until it was accepted.
    item = await here.deliver(await change(here, "g-1", owner_handle="@zoe@a.example.org"))
    there.network.calls.clear()
    assert (await find(here, "REAL")).people == [bob]
    await here.incoming.accept(ALICE, str(item))
    assert {person.handle for person in (await find(here, "real")).people} == {
        BOB,
        zoe.handle,
    }
    assert (await find(here, "0% r")).people == [bob]
    for query in ("re", "\0\0\0\0", "%%%", "@bob", "bob@", "someone@nowhere", ""):
        assert (await find(here, query)).people == [], query
    assert there.asked == []
    await here.replica.set("blocked_instances", [A])
    assert (await find(here, "real")).people == []


@both_databases
async def test_nobody_is_found_or_asked_while_federation_is_off(
    here: Side, there: Elsewhere
) -> None:
    there.profiles["bob"] = profile()
    await find(here, BOB)
    there.network.calls.clear()
    for setting, value in (("mode", "off"), ("mode", "allowlist")):
        await here.replica.set(setting, value)
        assert (await find(here, BOB)).model_dump() == {
            "people": [],
            "lookup": None,
            "local_username": None,
        }
        assert (await find(here, "Example")).people == []
    # Our own handle means somebody here, whom the local search finds.
    await here.replica.set("mode", "open")
    assert (await find(here, "@alice@here.example.org")).lookup is None
    assert await here.people.local_query("@Alice@HERE.example.org") == "@alice"
    assert there.asked == []
    await here.replica.set("mode", "off")
    assert await here.people.local_query("@alice@here.example.org") == "@alice@here.example.org"


@both_databases
async def test_sharing_a_project_finds_local_people_first(here: Side, there: Elsewhere) -> None:
    await add_person(here.factory, "bob@a.example.org", "bobby", name="Local Example")
    there.profiles["bob"] = profile()
    project = await here.add_project(ALICE)
    service = ProjectManagementService(here.factory, remote_people=here.people)
    plain = ProjectManagementService(here.factory)

    async def search(query: str, of: ProjectManagementService = service) -> list[dict[str, Any]]:
        return await of.find_recipients(project.resource_id, ALICE, query)

    local = {"email": "bob@a.example.org", "name": "Local Example", "username": "bobby"}
    # Without the first "@" it is the address of somebody here.
    assert await search("bob@a.example.org") == [local]
    assert there.asked == []
    # Also when that account is disabled: its address is not for the other server.
    await add_person(here.factory, "Gone@a.example.org", "gone", is_active=False)
    assert await search("gone@a.example.org") == []
    assert there.asked == []
    [bob] = await search(BOB)
    assert "email" not in bob
    assert (bob["handle"], bob["target_ref"]) == (BOB, (await stored(here))[0].principal_id)
    async with here.factory() as session:
        await here.grants.create(
            session, owner_email=ALICE, resource=project, target_ref=bob["target_ref"]
        )
        await session.commit()
    assert [found.get("handle") for found in await search("example")] == [None, BOB]
    there.network.instances[A] = unreachable
    with pytest.raises(ProjectManagementError) as caught:
        await search("@zoe@a.example.org")
    assert caught.value.status == 503

    await here.replica.set("mode", "off")
    for query in ("example", "bob@a.example.org", "@bobby", BOB, "@zoe@a.example.org"):
        assert await search(query) == await search(query, plain)


@pytest.mark.parametrize("tables", [tuple(Base.metadata.tables)])
async def test_agents_find_remote_people_as_channel_targets_for_managed_chats_only(
    here: Side, there: Elsewhere
) -> None:
    there.profiles["bob"] = profile()
    await add_person(here.factory, "carol@example.com", "carol", name="Carol")
    async with here.factory() as session:
        await create_agent(session, agent_id="helper", owner_email=ALICE, name="Helper")
        # Besides the app account that every agent has.
        await create_channel_account(
            session,
            account_id="signal",
            channel_type="signal",
            display_name="Signal",
            agent_id="helper",
            user_email=ALICE,
        )
        await session.commit()
    tools = build_channel_tool_handlers(
        here.factory, application_secret="synthetic-secret", remote_people=here.people
    )
    context = ToolExecutionContext(
        executor_handle=ExecutorHandle(executor_id="test", executor_type="in_process"),
        runtime_metadata={"runtime_access": {"user_email": ALICE}},
    )

    async def search(query: str, **filters: Any) -> Any:
        return await tools["search_channel_targets"]({"query": query, **filters}, context)

    result = await search(BOB)
    [target] = result["targets"]
    assert result["remote_lookup"] == "found"
    assert (target["channel_type"], target["handle"], target["kind"]) == (
        "federated",
        BOB,
        "direct",
    )
    assert (await search(BOB, channel_type="federated"))["targets"][0]["handle"] == BOB
    for filters in ({"channel_type": "web"}, {"channel_type": "signal"}, {"kinds": ["group"]}):
        assert (await search(BOB, **filters))["targets"] == []
    # The full handle of somebody here finds that account and asks nobody.
    [local] = (await search("@carol@here.example.org"))["targets"]
    assert (local["channel_type"], local["username"]) == ("web", "carol")
    assert len([call for call in there.asked if "carol" in call[0]]) == 0

    send = {"target_ref": target["target_ref"], "content": "Hello", "idempotency_key": "k"}
    with pytest.raises(
        ValueError, match="start a managed chat with agent_conversation_create_channel"
    ):
        await tools["send_channel_message"](send, context)
    await here.replica.set("mode", "off")
    result = await search(BOB)
    assert result["targets"] == [] and "remote_lookup" not in result


# --- Local sharing never takes them for somebody here ---


@both_databases
async def test_a_remote_person_is_never_taken_for_an_account(here: Side) -> None:
    ref = await here.meet()
    # An account that could be confused with the person.
    await add_person(here.factory, "bob@a.example.org", "bob")
    async with here.factory() as session:
        for reference in (BOB, f" {BOB} ", ref, "@bob@localhost", "@@bob"):
            with pytest.raises(RemotePersonError):
                await person_email(session, reference)
        for reference in ("bob@a.example.org", "@bob", "bob", "BOB@a.example.org"):
            assert await person_email(session, reference) == "bob@a.example.org"
        for reference in ("fpr_short", "nobody@example.com"):
            assert await person_email(session, reference) == reference


async def test_a_known_person_can_be_named_by_the_reference(here: Side) -> None:
    ref = await here.meet()
    person = await here.people.person(ref)
    assert person is not None and person.handle == BOB
    assert await here.people.person("fpr_unknown") is None
