"""Grants to people on other instances: who may do what, and how every grant ends.

Projects stand in for the resource types that later register themselves.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, update

from cognis.core.artifact_maintenance import expire_unused_uploads
from cognis.core.federation.access import ShareableType, SharedResource, SharedType
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.grants import GrantOrigin, revoke_grants_of_owner
from cognis.core.invariants import check_invariants, reconcile_invariants
from cognis.core.user_deletion import delete_user_data
from cognis.store.federation_models import (
    FederationGrantRow,
    FederationInboundItemRow,
    FederationOutboxRow,
    FederationUserBlockRow,
)
from cognis.store.models import (
    Agent,
    ArtifactRecordRow,
    Base,
    InboxNotificationRow,
    ProjectRow,
    User,
)
from cognis.store.queries import (
    create_artifact_record,
    disable_user,
    enable_user,
    lock_user,
    set_agent_status,
    update_agent,
    update_project,
)
from tests.unit.content_trash_env import (
    OWNER,
    TrashEnv,
    person,
    trash_env,  # noqa: F401 - fixture
)
from tests.unit.federation_env import (
    ALICE,
    A,
    B,
    Clock,
    Cluster,
    Database,
    Network,
    add_person,
    config,
    database,
)
from tests.unit.federation_sharing_env import PROJECT, TABLES, Side, change

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    return Clock(monkeypatch)


@pytest.fixture
def tables() -> tuple[str, ...]:
    """The tables a test needs besides those of federation."""
    return TABLES


@pytest.fixture
async def db(backend: str, tables: tuple[str, ...], tmp_path: Path) -> AsyncIterator[Database]:
    async with database(backend, tmp_path, tables=tables) as opened:
        yield opened


@pytest.fixture
async def cluster(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> AsyncIterator[Cluster]:
    opened = Cluster(db, config(monkeypatch, tmp_path), Network(), monkeypatch)
    yield opened
    await opened.close()


@pytest.fixture
async def here(cluster: Cluster, tmp_path: Path) -> Side:
    """An instance where alice can share projects."""
    side = Side(await cluster.replica(), tmp_path)
    side.sharing.access.register(SharedType.PROJECT, PROJECT)
    await add_person(side.factory, ALICE, "alice", name="Alice Example")
    return side


async def share(side: Side, resource: SharedResource, target_ref: str, **options: Any) -> str:
    async with side.factory() as session:
        grant = await side.grants.create(
            session, owner_email=ALICE, resource=resource, target_ref=target_ref, **options
        )
        await session.commit()
    return grant.grant_id


async def grant_row(side: Side, grant_id: str) -> FederationGrantRow:
    async with side.factory() as session:
        row = await session.get(FederationGrantRow, grant_id)
        assert row is not None
        return row


async def may(
    side: Side, grant_id: str, username: str = "bob", origin: Any = A, **how: Any
) -> bool:
    async with side.factory() as session:
        access = await side.sharing.access.authorize(session, origin, username, grant_id, **how)
        return access is not None


async def outgoing(side: Side) -> dict[str, tuple[str | None, int]]:
    """The events that wait, by resource: for whom and about which version."""
    return {
        row.resource_id: (row.recipient, row.version)
        for row in await side.replica.rows(FederationOutboxRow)
    }


async def refused(operation: Any) -> tuple[int, str]:
    with pytest.raises(FederationSharingError) as caught:
        await operation
    return caught.value.status, caught.value.code


# --- Sharing and access ---


@both_databases
async def test_an_owner_shares_changes_and_revokes(here: Side) -> None:
    garden, bob = await here.add_project(ALICE), await here.meet()
    grant_id = await share(here, garden, bob, capabilities=["documents"])
    async with here.factory() as session:
        access = await here.sharing.access.authorize(session, A, "bob", grant_id)
        owner = await session.get(User, ALICE)
    assert access is not None and owner is not None
    assert (str(access.handle), access.owner_email) == ("@bob@a.example.org", ALICE)
    assert (access.title, access.resource, access.principal_id) == ("Garden", garden, bob)
    # The other side stores the name, so it is fixed from now on.
    assert owner.username_locked_at is not None
    assert await outgoing(here) == {grant_id: ("bob", 1)}

    assert await may(here, grant_id, capability="documents", lock=True)
    assert not await may(here, grant_id, capability="agents")
    async with here.factory() as session:
        changed = await here.grants.change(
            session,
            owner_email=ALICE,
            grant_id=grant_id,
            expected_version=1,
            capabilities=["agents"],
        )
        await session.commit()
        stale = here.grants.change(
            session,
            owner_email=ALICE,
            grant_id=grant_id,
            expected_version=1,
            capabilities=["documents"],
        )
        assert await refused(stale) == (409, "version_conflict")
    assert changed.version == 2
    assert [await may(here, grant_id, capability=name) for name in ("documents", "agents")] == [
        False,
        True,
    ]

    async with here.factory() as session:
        for _ in range(2):
            revoked = await here.grants.revoke(session, owner_email=ALICE, grant_id=grant_id)
            assert (revoked.status, revoked.version) == ("revoked", 3)
        await session.commit()
    assert not await may(here, grant_id)
    assert await outgoing(here) == {grant_id: ("bob", 3)}

    # Sharing again is a new grant, and the old one stays what it is.
    again = await share(here, garden, bob)
    assert (await may(here, again), await may(here, grant_id)) == (True, False)
    async with here.factory() as session:
        listed = await here.grants.list_grants(session, owner_email=ALICE, resource=garden)
        nothing = await here.grants.list_grants(
            session, owner_email="carol@example.com", resource=garden
        )
    assert {(grant.grant_id, grant.status) for grant in listed} == {
        (again, "active"),
        (grant_id, "revoked"),
    }
    assert listed[0].person.handle == "@bob@a.example.org"
    assert nothing == []


@both_databases
async def test_every_condition_ends_access_at_once_and_only_a_revoke_for_good(here: Side) -> None:
    garden, bob = await here.add_project(ALICE), await here.meet()
    grant_id = await share(here, garden, bob)

    async def owner(change: Any, *arguments: Any) -> None:
        async with here.factory() as session:
            await change(session, ALICE, *arguments)
            await session.commit()

    async def set_project(**values: Any) -> None:
        async with here.factory() as session:
            await session.execute(update(ProjectRow).values(**values))
            await session.commit()

    async def readable() -> bool:
        return await here.grants.read(A, "bob", grant_id) is not None

    assert await may(here, grant_id)
    for setting, off, on in (
        ("mode", "off", "open"),
        ("mode", "allowlist", "open"),
        ("blocked_instances", [A], []),
    ):
        await here.replica.set(setting, off)
        assert not await may(here, grant_id), (setting, off)
        await here.replica.set(setting, on)
        assert await may(here, grant_id)
    await owner(disable_user, "admin@example.com")
    # No answer, instead of one that says it ended: the owner may come back.
    assert (await may(here, grant_id), await readable()) == (False, False)
    await owner(enable_user)
    assert (await may(here, grant_id), await readable()) == (True, True)
    await set_project(status="paused")
    assert (await may(here, grant_id), await readable()) == (False, False)
    await set_project(status="active")
    assert await may(here, grant_id)

    for username, origin in (("mallory", A), ("bob", B), ("alice", A)):
        assert not await may(here, grant_id, username, origin)
        assert await here.grants.read(origin, username, grant_id) is None
        assert await here.grants.decline(origin, username, grant_id) is None
    assert not await may(here, "fgr_unknown")
    assert (await grant_row(here, grant_id)).version == 1


@both_databases
async def test_what_cannot_be_shared_is_refused(here: Side) -> None:
    garden, bob = await here.add_project(ALICE), await here.meet()
    await add_person(here.factory, "carol@example.com", "carol")
    carols = await here.add_project("carol@example.com")
    for resource_type in (SharedType.DOCUMENT, SharedType.AGENT):
        thing = SharedResource(resource_type, "x")
        assert await refused(share(here, thing, bob)) == (422, "remote_person_unsupported")
    assert await refused(share(here, carols, bob)) == (404, "not_found")
    assert await refused(share(here, garden, "fpr_unknown")) == (404, "person_not_found")
    assert await refused(share(here, garden, bob, capabilities=["act"])) == (
        422,
        "invalid_capabilities",
    )
    await here.replica.set("mode", "off")
    assert await refused(share(here, garden, bob)) == (409, "federation_inactive")
    await here.replica.set("mode", "open")
    assert await here.replica.count(FederationGrantRow) == 0

    grant_id = await share(here, garden, bob)
    assert await refused(share(here, garden, bob)) == (409, "already_shared")
    # Another reason to have access is another grant.
    await share(here, garden, bob, origin=GrantOrigin.PROJECT)
    async with here.factory() as session:
        wrong = here.grants.revoke(session, owner_email="carol@example.com", grant_id=grant_id)
        assert await refused(wrong) == (404, "not_found")
    with pytest.raises(ValueError, match="already"):
        here.sharing.access.register(SharedType.PROJECT, PROJECT)


# --- What the other side reads and answers ---


@both_databases
async def test_the_person_reads_the_state_and_declines(here: Side) -> None:
    garden = await here.add_project(ALICE, "Garden\u202e of\nAlice")
    grant_id = await share(here, garden, await here.meet(), capabilities=["documents"])
    told = await here.grants.read(A, "bob", grant_id)
    assert told is not None
    assert told.model_dump(mode="json") == {
        "status": "active",
        "version": 1,
        "kind": "project",
        "title": "Garden of Alice",
        "owner_handle": "@alice@here.example.org",
        "owner_name": "Alice Example",
        "capabilities": ["documents"],
        "agent_id": None,
        "last_message_at": None,
        "last_result_at": None,
    }
    assert await here.grants.decline(A, "bob", grant_id) == "declined"
    assert await here.grants.decline(A, "bob", grant_id) == "declined"
    assert not await may(here, grant_id)
    told = await here.grants.read(A, "bob", grant_id)
    # What the project is called by now is none of their business any more.
    assert told is not None
    assert (told.status, told.version, told.title, told.owner_name) == ("declined", 2, "", "")
    [notice] = here.announced
    assert (notice.user_email, notice.kind) == (ALICE, "federation.share.declined")
    assert notice.body == ("bob (@bob@a.example.org) declined your project “Garden of Alice”.")
    async with here.factory() as session:
        await here.grants.revoke(session, owner_email=ALICE, grant_id=grant_id)
        await session.commit()
    assert (await grant_row(here, grant_id)).status == "declined"


@both_databases
async def test_a_declined_document_share_leads_to_the_document(here: Side) -> None:
    async def lock(*_: Any) -> None:
        pass

    async def title(*_: Any) -> str:
        return "Trip plan"

    here.sharing.access.register(SharedType.DOCUMENT, ShareableType(frozenset(), lock, title))
    document = SharedResource(SharedType.DOCUMENT, "dlv_" + "1" * 32, "deliverable")
    grant_id = await share(here, document, await here.meet())

    assert await here.grants.decline(A, "bob", grant_id) == "declined"

    [notice] = here.announced
    assert (notice.kind, notice.href) == ("federation.share.declined", f"/d/dlv_{'1' * 32}")


async def two_controllers(cluster: Cluster, here: Side, tmp_path: Path) -> Side:
    other = Side(await cluster.replica(), tmp_path)
    other.sharing.access.register(SharedType.PROJECT, PROJECT)
    return other


@pytest.mark.parametrize("backend", ["postgres"])
async def test_a_decline_and_a_revoke_at_once_end_a_grant_once(
    cluster: Cluster, here: Side, tmp_path: Path
) -> None:
    other = await two_controllers(cluster, here, tmp_path)
    bob = await here.meet()

    async def revoke(grant_id: str) -> None:
        async with other.factory() as session:
            await other.grants.revoke(session, owner_email=ALICE, grant_id=grant_id)
            await session.commit()

    ends = set()
    for number in range(12):
        grant_id = await share(here, await here.add_project(ALICE, f"Plan {number}"), bob)
        racers = [here.grants.decline(A, "bob", grant_id), revoke(grant_id)]
        await asyncio.gather(*(racers if number % 2 else reversed(racers)))
        ended = await grant_row(here, grant_id)
        ends.add(ended.status)
        # Bob's instance is told of a revoke, not of its own decline.
        told = 2 if ended.status == "revoked" else 1
        assert (ended.version, (await outgoing(here))[grant_id]) == (2, ("bob", told))
        declines = [notice for notice in here.announced if f"Plan {number}”" in notice.body]
        assert len(declines) == (ended.status == "declined")
    assert ends <= {"declined", "revoked"}
    assert await here.replica.count(InboxNotificationRow) == len(here.announced)


@pytest.mark.parametrize("backend", ["postgres"])
async def test_a_decline_waits_for_the_deletion_of_the_owner(
    cluster: Cluster, here: Side, tmp_path: Path
) -> None:
    """Both take the account before the grant, so neither has to be aborted."""
    other = await two_controllers(cluster, here, tmp_path)
    grant_id = await share(here, await here.add_project(ALICE), await here.meet())
    async with here.factory() as deletion:
        await lock_user(deletion, ALICE)
        declining = asyncio.create_task(other.grants.decline(A, "bob", grant_id))
        await asyncio.sleep(0.3)
        assert not declining.done()
        assert await revoke_grants_of_owner(deletion, ALICE) == 1
        await deletion.commit()
    assert await declining == "revoked"
    assert (await grant_row(here, grant_id)).version == 2


@pytest.mark.parametrize("backend", ["postgres"])
async def test_two_controllers_share_the_same_thing_once(
    cluster: Cluster, here: Side, tmp_path: Path
) -> None:
    other = await two_controllers(cluster, here, tmp_path)
    garden, bob = await here.add_project(ALICE), await here.meet()
    results = await asyncio.gather(
        *(share(side, garden, bob) for side in (here, other) * 3), return_exceptions=True
    )
    assert sum(isinstance(result, str) for result in results) == 1
    assert {result.code for result in results if isinstance(result, FederationSharingError)} == {
        "already_shared"
    }
    assert len(await outgoing(here)) == 1


@pytest.mark.parametrize("backend", ["postgres"])
@pytest.mark.parametrize("first", ["share", "archive"])
async def test_nothing_stays_shared_when_it_is_archived_at_the_same_time(
    cluster: Cluster, here: Side, tmp_path: Path, first: str
) -> None:
    """Whoever holds the project's lock first, the other one waits and sees the result."""
    other = await two_controllers(cluster, here, tmp_path)
    garden, bob = await here.add_project(ALICE), await here.meet()

    async def create(session: Any) -> None:
        await here.grants.create(session, owner_email=ALICE, resource=garden, target_ref=bob)

    async def archive(session: Any) -> None:
        await update_project(session, garden.resource_id, status="archived")

    steps = [create, archive] if first == "share" else [archive, create]
    async with here.factory() as one, other.factory() as two:
        await steps[0](one)
        waiting = asyncio.create_task(steps[1](two))
        await asyncio.sleep(0.3)
        assert not waiting.done()
        await one.commit()
        if first == "share":
            await waiting
            await two.commit()
        else:
            assert await refused(waiting) == (404, "not_found")
    assert [row.status for row in await here.replica.rows(FederationGrantRow)] == (
        ["revoked"] if first == "share" else []
    )


# --- What ends with something else ---


@both_databases
async def test_grants_end_with_their_project_or_agent(here: Side) -> None:
    async def title(*_: Any) -> str:
        return "Helper"

    async def lock(*_: Any) -> None:
        pass

    here.sharing.access.register(SharedType.AGENT, ShareableType(frozenset(), lock, title))
    bob = await here.meet()

    async def shared_agent(agent_id: str) -> str:
        async with here.factory() as session:
            session.add(
                Agent(agent_id=agent_id, name="Helper", owner_email=ALICE, agent_type="primary")
            )
            await session.commit()
        return await share(here, SharedResource(SharedType.AGENT, agent_id), bob)

    archived = await share(here, garden := await here.add_project(ALICE), bob)
    deleted = await share(here, shed := await here.add_project(ALICE), bob)
    renamed = await share(here, house := await here.add_project(ALICE), bob)
    first, second = await shared_agent("agent-1"), await shared_agent("agent-2")
    paused = await shared_agent("agent-3")
    async with here.factory() as session:
        await update_project(session, garden.resource_id, status="archived")
        await update_project(session, shed.resource_id, status="deleted")
        await update_project(session, house.resource_id, name="House")
        await set_agent_status(session, "agent-1", "archived")
        await update_agent(session, "agent-2", updates={"status": "archived"})
        await set_agent_status(session, "agent-3", "suspended")
        await session.commit()
    for grant_id in (archived, deleted, first, second):
        assert (await grant_row(here, grant_id)).status == "revoked"
        assert (await outgoing(here))[grant_id] == ("bob", 2)
    for grant_id in (renamed, paused):
        assert (await grant_row(here, grant_id)).status == "active"
    async with here.factory() as session:
        await update_project(session, garden.resource_id, status="active")
        await session.commit()
    assert not await may(here, archived)


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize("tables", [tuple(Base.metadata.tables)])
async def test_grants_and_items_end_with_the_account(here: Side, clock: Clock) -> None:
    garden, bob = await here.add_project(ALICE), await here.meet()
    grant_id = await share(here, garden, bob, capabilities=["agents"])
    accepted = await here.deliver(await change(here, "used"))
    await here.incoming.accept(ALICE, str(accepted))
    # Alice never reacted to this one, so its owner must not hear that she existed.
    await here.deliver(await change(here, "unseen"))
    await here.incoming.block(ALICE, "@zoe@a.example.org")
    async with here.factory() as session:
        # Someone else takes the project over, which otherwise keeps the account.
        await add_person(here.factory, "carol@example.com", "carol")
        await session.execute(update(ProjectRow).values(owner_email="carol@example.com"))
        await disable_user(session, ALICE, "carol@example.com")
        deleted = await delete_user_data(
            session, ALICE, actor_email="carol@example.com", artifact_store=here.store
        )
        await session.commit()
    assert "federation_grants" not in deleted
    row = await grant_row(here, grant_id)
    assert (row.owner_email, row.status, row.version) == (None, "revoked", 2)
    assert await outgoing(here) == {grant_id: ("bob", 2), "used": ("alice", 1)}
    for table in (FederationInboundItemRow, FederationUserBlockRow):
        assert await here.replica.count(table) == 0
    told = await here.grants.read(A, "bob", grant_id)
    assert told is not None
    assert (told.status, told.owner_handle, told.owner_name) == (
        "revoked",
        "@alice@here.example.org",
        "",
    )


@pytest.mark.parametrize("document_kind", ["deliverable", "artifact"])
async def test_grants_end_with_a_document_in_trash(
    trash_env: TrashEnv,  # noqa: F811
    document_kind: Any,
) -> None:
    env = trash_env
    document = await (env.document() if document_kind == "deliverable" else env.file())
    async with env.factory() as session:
        await _grant_document(session, document, document_kind)
    result = await env.service.trash(person(), document_kind, document)
    async with env.factory() as session:
        [grant] = await session.scalars(select(FederationGrantRow))
        assert (grant.status, grant.version) == ("revoked", 2)
        [event] = await session.scalars(select(FederationOutboxRow))
        assert (event.resource_id, event.version) == (grant.grant_id, 2)
    await env.service.restore(person(), result.entry.trash_id)
    async with env.factory() as session:
        assert await session.scalar(select(FederationGrantRow.status)) == "revoked"


async def _grant_document(session: Any, resource_id: str, document_kind: str) -> None:
    from cognis.core.federation.instances import ensure_instance, utc_now
    from cognis.core.federation.people import remember_person

    bob = await remember_person(session, await ensure_instance(session, A), "bob")
    now = utc_now()
    session.add(
        FederationGrantRow(
            grant_id="fgr_1",
            owner_email=OWNER,
            owner_username="owner",
            resource_type="document",
            resource_id=resource_id,
            document_kind=document_kind,
            principal_id=bob.principal_id,
            capabilities=[],
            origin="share",
            version=1,
            status="active",
            created_at=now,
            updated_at=now,
        )
    )
    await session.commit()


async def test_grants_end_with_an_expired_upload(trash_env: TrashEnv) -> None:  # noqa: F811
    now = datetime.now(UTC)
    async with trash_env.factory() as session:
        for artifact_id in ("art_gone", "art_kept"):
            await create_artifact_record(
                session,
                artifact_id=artifact_id,
                owner_email=OWNER,
                namespace="uploads",
                object_id=artifact_id,
                filename="notes.txt",
                purpose="upload",
                kind="file",
                mime_type="text/plain",
                size_bytes=4,
                status="temporary",
                expires_at=now + timedelta(hours=-1 if artifact_id == "art_gone" else 1),
            )
        await _grant_document(session, "art_gone", "artifact")
        rows = list(await session.scalars(select(ArtifactRecordRow)))
        assert await expire_unused_uploads(session, rows, now=now) == []
        await session.commit()
        assert await session.scalar(select(FederationGrantRow.status)) == "revoked"


async def test_a_document_keeps_its_grants_while_one_of_its_revisions_stays(
    trash_env: TrashEnv,  # noqa: F811
) -> None:
    env = trash_env
    first = await env.file()
    second = await env.file(lineage_id=first, revision=2, supersedes=first)
    # Another document uses exactly the second revision.
    await env.document(
        rich={"type": "report", "blocks": [{"type": "figure", "media": {"ref": second}}]}
    )
    now = datetime.now(UTC)
    async with env.factory() as session:
        await session.execute(
            update(ArtifactRecordRow)
            .where(ArtifactRecordRow.artifact_id.in_((first, second)))
            .values(status="temporary", expires_at=now - timedelta(hours=1))
        )
        await _grant_document(session, first, "artifact")
        rows = list(await session.scalars(select(ArtifactRecordRow)))
        assert await expire_unused_uploads(session, rows, now=now) == [second]
        await session.commit()
        assert await session.scalar(select(FederationGrantRow.status)) == "active"


# --- Repair ---


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize("tables", [tuple(Base.metadata.tables)])
async def test_grants_without_their_resource_are_found_and_ended(here: Side) -> None:
    bob = await here.meet()
    lost = await share(here, garden := await here.add_project(ALICE), bob)
    kept = await share(here, await here.add_project(ALICE), bob)

    async def reports(check: Any) -> tuple[int, int]:
        async with here.factory() as session:
            [report] = [
                report
                for report in await check(session)
                if report.category == "federation_grants_without_resource"
            ]
        return report.current_count, report.reconciled_count

    assert await reports(check_invariants) == (0, 0)
    async with here.factory() as session:
        # As if some path had forgotten the grants.
        await session.execute(
            update(ProjectRow)
            .where(ProjectRow.project_id == garden.resource_id)
            .values(status="archived")
        )
        await session.commit()
        await _orphan(session, bob)
    assert await reports(check_invariants) == (4, 0)
    assert await reports(reconcile_invariants) == (0, 4)
    assert await reports(reconcile_invariants) == (0, 0)
    assert (await grant_row(here, lost)).status == "revoked"
    assert (await grant_row(here, kept)).status == "active"
    assert (await outgoing(here))[lost] == ("bob", 2)


async def _orphan(session: Any, target_ref: str) -> None:
    """Grants for things that never existed, or whose owner has no account any more."""
    from cognis.core.federation.instances import utc_now

    for number, (resource_type, owner) in enumerate(
        (("document", ALICE), ("agent", ALICE), ("project", None))
    ):
        session.add(
            FederationGrantRow(
                grant_id=f"fgr_{number}",
                owner_email=owner,
                owner_username="alice",
                resource_type=resource_type,
                resource_id="gone",
                document_kind=None,
                principal_id=target_ref,
                capabilities=[],
                origin="share",
                version=1,
                status="active",
                created_at=utc_now(),
                updated_at=utc_now(),
            )
        )
    await session.commit()
