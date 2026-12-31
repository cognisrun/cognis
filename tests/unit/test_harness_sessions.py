"""Harness session rows and transcript parts on real databases and object stores.

Stored objects are listed directly (``os.walk`` or the S3 SDK), never through the
artifact store under test.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import boto3
import pytest
import sqlalchemy as sa
from botocore.config import Config
from sqlalchemy import schema as sa_schema
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from cognis.artifacts.store import ArtifactStore, ArtifactStoreConfig
from cognis.core.invariants import harness_sessions
from cognis.core.invariants.harness_sessions import HarnessSessionReconciler
from cognis.core.storage_inventory import StorageInventoryService
from cognis.core.user_deletion import delete_user_data
from cognis.providers.llm.harness.sessions import (
    HarnessSessionRecord,
    HarnessSessionStore,
    HarnessTranscriptUnavailable,
    StaleHarnessEpoch,
)
from cognis.providers.llm.harness_contracts import (
    HARNESS_TRANSCRIPT_PART_BYTES,
    HarnessKind,
    HarnessTranscriptEvent,
)
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import ArtifactRecordRow, Base, HarnessSessionRow, Session
from cognis.store.queries import (
    create_agent,
    create_conversation,
    create_llm_provider,
    create_session,
    create_user,
    delete_conversation,
    delete_llm_provider,
    delete_sessions_for_conversation,
    disable_user,
    set_conversation_status,
)

S3_ENDPOINT = os.environ.get("COGNIS_BINARY_TEST_S3_ENDPOINT")
S3_ACCESS_KEY = os.environ.get("COGNIS_BINARY_TEST_S3_ACCESS_KEY", "test")
S3_SECRET_KEY = os.environ.get("COGNIS_BINARY_TEST_S3_SECRET_KEY", "test")
OWNER = "alice@example.com"
MIB = 1024 * 1024


@dataclass
class Objects:
    """An object store and direct access to what it holds."""

    store: ArtifactStore
    listing: Callable[[], dict[str, int]]
    get: Callable[[str], bytes]
    put: Callable[[str, bytes], None]
    remove: Callable[[str], None]

    def parts(self) -> set[str]:
        """Keys of the stored parts, without the backend's metadata sidecars."""
        return {key for key in self.listing() if not key.endswith(".metadata.json")}


def _filesystem(root: Path) -> Objects:
    root.mkdir()

    def listing() -> dict[str, int]:
        return {
            path.relative_to(root).as_posix(): path.stat().st_size
            for path in root.rglob("*")
            if path.is_file()
        }

    return Objects(
        ArtifactStore(
            ArtifactStoreConfig(path=str(root), signing_secret="harness", compression="zstd")
        ),
        listing,
        lambda key: (root / key).read_bytes(),
        lambda key, content: (root / key).write_bytes(content) and None,
        lambda key: (root / key).unlink(),
    )


@pytest.fixture(
    params=[
        "filesystem",
        pytest.param(
            "s3",
            marks=pytest.mark.skipif(
                not S3_ENDPOINT, reason="Requires an explicitly task-owned loopback S3 service"
            ),
        ),
    ]
)
def objects(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Objects]:
    if request.param == "filesystem":
        yield _filesystem(tmp_path / "objects")
        return
    assert S3_ENDPOINT is not None
    assert urlsplit(S3_ENDPOINT).hostname in {"127.0.0.1", "localhost"}
    bucket = "harness-sessions-" + uuid.uuid4().hex[:12]
    sdk = boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT,
        aws_access_key_id=S3_ACCESS_KEY,
        aws_secret_access_key=S3_SECRET_KEY,
        region_name="us-east-1",
        config=Config(signature_version="s3v4"),
    )
    sdk.create_bucket(Bucket=bucket)

    def listing() -> dict[str, int]:
        return {
            item["Key"]: item["Size"]
            for page in sdk.get_paginator("list_objects_v2").paginate(Bucket=bucket)
            for item in page.get("Contents", [])
        }

    try:
        yield Objects(
            ArtifactStore(
                ArtifactStoreConfig(
                    backend="s3",
                    s3_endpoint=S3_ENDPOINT,
                    s3_bucket=bucket,
                    s3_access_key=S3_ACCESS_KEY,
                    s3_secret_key=S3_SECRET_KEY,
                    s3_region="us-east-1",
                    signing_secret="harness",
                    compression="zstd",
                )
            ),
            listing,
            lambda key: sdk.get_object(Bucket=bucket, Key=key)["Body"].read(),
            lambda key, content: sdk.put_object(Bucket=bucket, Key=key, Body=content) and None,
            lambda key: sdk.delete_object(Bucket=bucket, Key=key) and None,
        )
    finally:
        for key in listing():
            sdk.delete_object(Bucket=bucket, Key=key)
        sdk.delete_bucket(Bucket=bucket)


@pytest.fixture(params=["sqlite", "postgresql"])
async def factory(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Any]:
    admin = schema = None
    if request.param == "sqlite":
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/harness.db")
    else:
        database_url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not database_url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        url = make_url(database_url).set(drivername="postgresql+asyncpg")
        schema = f"harness_{uuid.uuid4().hex}"
        admin = create_async_engine(url)
        async with admin.begin() as connection:
            await connection.execute(sa_schema.CreateSchema(schema))
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield create_session_factory(engine)
    finally:
        await engine.dispose()
        if admin is not None and schema is not None:
            async with admin.begin() as connection:
                await connection.execute(sa_schema.DropSchema(schema, cascade=True))
            await admin.dispose()


@dataclass
class World:
    """Alice with one conversation of two sessions, another conversation, two providers."""

    factory: Any
    objects: Objects
    store: HarnessSessionStore
    conversation_id: str
    session_id: str
    next_session_id: str
    other_session_id: str

    async def claim(self, session_id: str | None = None, **overrides: Any) -> HarnessSessionRecord:
        return await self.store.claim(
            session_id or self.session_id,
            **{
                "provider_id": "claude",
                "harness": HarnessKind.CLAUDE_CODE,
                "model": "model-a",
                "executor_id": "executor-1",
                "credential_fingerprint": "fingerprint-1",
                **overrides,
            },
        )

    def interrupted(self, hook: Callable[[], Any]) -> HarnessSessionStore:
        """A store that runs ``hook`` whenever it is about to open a database session.

        In a commit that is the point between the part write and the row update.
        """

        @asynccontextmanager
        async def session() -> AsyncIterator[Any]:
            await hook()
            async with self.factory() as db:
                yield db

        return HarnessSessionStore(session, self.objects.store)  # type: ignore[arg-type]


@pytest.fixture
async def world(factory: Any, objects: Objects) -> World:
    async with factory() as db:
        for email in (OWNER, "admin@example.com"):
            await create_user(db, email, email, "hash")
        await create_agent(db, agent_id="agent", owner_email=OWNER, name="Agent")
        for provider_id in ("claude", "claude-2"):
            await create_llm_provider(
                db,
                provider_id=provider_id,
                display_name=provider_id,
                location="executor",
                backend="claude_code",
                config={},
            )
        conversation = await create_conversation(db, OWNER, "agent", "web")
        other = await create_conversation(db, OWNER, "agent", "web")
        ids = [
            (await create_session(db, item.conversation_id, OWNER, "agent")).session_id
            for item in (conversation, conversation, other)
        ]
        conversation_id = conversation.conversation_id
        await db.commit()
    return World(
        factory, objects, HarnessSessionStore(factory, objects.store), conversation_id, *ids
    )


def event(*entries: dict[str, Any], subpath: str | None = None) -> HarnessTranscriptEvent:
    return HarnessTranscriptEvent(subpath=subpath, entries=list(entries))


async def commit(
    store: HarnessSessionStore,
    record: HarnessSessionRecord,
    anchor: str,
    *events: HarnessTranscriptEvent,
) -> HarnessSessionRecord:
    return await store.commit(
        record,
        anchor,
        events,
        native_session_id="native-1",
        native_version="2.1.0",
        config_fingerprint="config-1",
    )


async def transcript(
    store: HarnessSessionStore, record: HarnessSessionRecord
) -> dict[str | None, list[Any]]:
    """What the receiver of the chunks rebuilds: one JSON entry per line and subpath."""
    received: dict[str | None, bytearray] = defaultdict(bytearray)
    async for subpath, chunk in store.read_parts(record):
        assert 0 < len(chunk) <= HARNESS_TRANSCRIPT_PART_BYTES
        received[subpath] += chunk
    assert all(raw.endswith(b"\n") for raw in received.values())
    return {
        subpath: [json.loads(line) for line in raw[:-1].split(b"\n")]
        for subpath, raw in received.items()
    }


async def test_claim_creates_takes_over_and_resets(world: World) -> None:
    assert await world.store.load(world.session_id) is None
    created = await world.claim()
    assert (created.epoch, created.anchor, created.parts) == (1, None, ())
    assert uuid.UUID(created.harness_session_id)
    assert (created.conversation_id, created.user_email) == (world.conversation_id, OWNER)
    committed = await commit(world.store, created, "answer-1", event({"n": 1}))
    assert await world.store.load(world.session_id) == committed

    taken = await world.claim(model="model-b", executor_id="executor-2")
    assert taken.harness_session_id == created.harness_session_id
    assert (taken.epoch, taken.model, taken.executor_id) == (2, "model-b", "executor-2")
    assert (taken.anchor, taken.native_session_id) == ("answer-1", "native-1")
    assert await transcript(world.store, taken) == {None: [{"n": 1}]}

    reset = await world.claim(reset=True)
    assert reset.harness_session_id == created.harness_session_id
    assert (reset.epoch, reset.anchor, reset.native_session_id, reset.parts) == (3, None, None, ())
    assert world.objects.parts() == set()

    with pytest.raises(LookupError):
        await world.claim("missing-session")


@pytest.mark.parametrize(
    "change",
    [
        {"provider_id": "claude-2"},
        {"harness": "codex_cli"},
        {"credential_fingerprint": "fingerprint-2"},
    ],
)
async def test_a_transcript_never_moves_between_accounts(
    world: World, change: dict[str, Any]
) -> None:
    await commit(world.store, await world.claim(), "answer-1", event({"n": 1}))
    claimed = await world.claim(**change)
    assert (claimed.epoch, claimed.anchor, claimed.parts) == (2, None, ())
    assert world.objects.parts() == set()


async def test_concurrent_claims_have_one_winner_per_epoch(world: World) -> None:
    winners: list[HarnessSessionRecord] = []
    for _round in range(5):
        results = await asyncio.gather(
            *(world.claim(executor_id=f"executor-{n}") for n in range(6)), return_exceptions=True
        )
        won = [item for item in results if isinstance(item, HarnessSessionRecord)]
        assert all(isinstance(item, HarnessSessionRecord | StaleHarnessEpoch) for item in results)
        assert won
        winners += won
    # A late claim may win a later epoch, but never the same one.
    assert sorted(item.epoch for item in winners) == list(range(1, len(winners) + 1))
    current = await world.store.load(world.session_id)
    assert current == max(winners, key=lambda item: item.epoch)


async def test_simultaneous_claims_of_one_epoch_have_one_winner(world: World) -> None:
    await world.claim()
    arrived = 0
    both = asyncio.Event()

    async def meet() -> None:
        # Each claim opens a session to read and one to write; hold the writes
        # until both claims have read the same epoch.
        nonlocal arrived
        arrived += 1
        if arrived == 4:
            both.set()
        if arrived > 2:
            await both.wait()

    racing = replace(world, store=world.interrupted(meet))
    results = await asyncio.gather(racing.claim(), racing.claim(), return_exceptions=True)
    assert sorted(type(item).__name__ for item in results) == [
        "HarnessSessionRecord",
        "StaleHarnessEpoch",
    ]


async def test_a_superseded_owner_changes_nothing(world: World) -> None:
    old = await commit(world.store, await world.claim(), "answer-1", event({"n": 1}))
    current = await world.claim(executor_id="executor-2")
    stored = world.objects.parts()

    with pytest.raises(StaleHarnessEpoch):
        await commit(world.store, old, "answer-2", event({"n": 2}))
    with pytest.raises(StaleHarnessEpoch):
        await commit(world.store, old, "answer-2")
    with pytest.raises(StaleHarnessEpoch):
        await world.store.invalidate(old)
    with pytest.raises(StaleHarnessEpoch):
        await world.store.rebind(old, world.next_session_id)

    assert await world.store.load(world.session_id) == current
    assert world.objects.parts() == stored
    assert await transcript(world.store, current) == {None: [{"n": 1}]}


async def test_a_superseded_merge_keeps_the_parts_it_would_replace(world: World) -> None:
    record = await world.claim()
    for n in range(15):
        record = await commit(world.store, record, f"answer-{n}", event({"n": n}))
    stored = world.objects.parts()
    assert len(stored) == 15
    current = await world.claim()

    with pytest.raises(StaleHarnessEpoch):
        await commit(world.store, record, "answer-15", event({"n": 15}))
    assert world.objects.parts() == stored
    assert await transcript(world.store, current) == {None: [{"n": n} for n in range(15)]}

    merged = await commit(world.store, current, "answer-15", event({"n": 15}))
    assert len(merged.parts) == len(world.objects.parts()) == 1
    assert await transcript(world.store, merged) == {None: [{"n": n} for n in range(16)]}


async def test_a_second_commit_from_one_record_cannot_drop_the_first(world: World) -> None:
    record = await world.claim()
    first = await commit(world.store, record, "answer-1", event({"n": 1}))
    with pytest.raises(StaleHarnessEpoch):
        await commit(world.store, record, "answer-2", event({"n": 2}))
    assert await world.store.load(world.session_id) == first
    assert await transcript(world.store, first) == {None: [{"n": 1}]}


@pytest.mark.parametrize("committed", [3, 15], ids=["append", "merge"])
async def test_a_crash_between_part_and_row_loses_nothing(world: World, committed: int) -> None:
    record = await world.claim()
    for n in range(committed):
        record = await commit(world.store, record, f"answer-{n}", event({"n": n}))

    async def crash() -> None:
        raise ConnectionResetError("controller lost")

    with pytest.raises(ConnectionResetError):
        await commit(world.interrupted(crash), record, "lost", event({"n": "lost"}))
    assert len(world.objects.parts()) == committed + 1  # the unnamed part

    recovered = await world.claim()
    assert recovered.anchor == f"answer-{committed - 1}"
    assert await transcript(world.store, recovered) == {None: [{"n": n} for n in range(committed)]}


async def test_entries_come_back_equal_and_in_order_per_subpath(world: World) -> None:
    main: list[dict[str, Any]] = [
        {"text": "Příliš žluťoučký kůň \u2028 \x85 \r\n 🚀", "nested": {"b": [1, None], "a": {}}},
        {"big": 2**80, "float": 0.1, "zero": -0.0, "exp": 1e300, "bool": True},
        {"lone surrogate": "\ud83d", "quote": '"\\/', "": ""},
        {"[": "]"},
        {},
    ]
    agent = [{"n": n, "text": "ž" * n} for n in range(6)]
    record = await world.claim()
    record = await commit(
        world.store,
        record,
        "answer-1",
        event(main[0]),
        event(agent[0], agent[1], subpath="subagents/agent-ž.jsonl"),
        event(main[1], main[2]),
        event(subpath="empty"),
        event({"other": True}, subpath=""),
        event(agent[2], subpath="subagents/agent-ž.jsonl"),
    )
    record = await commit(
        world.store,
        record,
        "answer-2",
        event(*agent[3:], subpath="subagents/agent-ž.jsonl"),
        event(*main[3:]),
    )
    expected = {None: main, "subagents/agent-ž.jsonl": agent, "": [{"other": True}]}
    assert await transcript(world.store, record) == expected

    for n in range(20):  # through merges
        record = await commit(world.store, record, f"more-{n}", event({"n": n}, subpath="later"))
    assert await transcript(world.store, record) == {
        **expected,
        "later": [{"n": n} for n in range(20)],
    }


async def test_a_commit_without_entries_moves_only_the_anchor(world: World) -> None:
    record = await commit(world.store, await world.claim(), "answer-1", event({"n": 1}))
    moved = await commit(world.store, record, "answer-2", event())
    assert (moved.anchor, moved.parts) == ("answer-2", record.parts)


@pytest.mark.parametrize("objects", ["filesystem"], indirect=True)
async def test_thousands_of_commits_stay_bounded(world: World) -> None:
    record = await world.claim()
    raw = 0
    for n in range(2000):
        entry = {"n": n, "text": f"{n:08d}" * 250}
        raw += len(json.dumps(entry))
        record = await commit(
            world.store, record, f"answer-{n}", event(entry, subpath=None if n % 3 else "agent")
        )
        assert len(record.parts) <= raw // MIB + 16
    assert len(world.objects.parts()) == len(record.parts)
    found = await transcript(world.store, await world.claim())
    assert [entry["n"] for entry in found[None]] == [n for n in range(2000) if n % 3]
    assert [entry["n"] for entry in found["agent"]] == list(range(0, 2000, 3))


async def test_a_large_commit_is_stored_and_read_in_bounded_pieces(world: World) -> None:
    small = await commit(world.store, await world.claim(), "answer-1", event({"n": "first"}))
    entries = [{"n": n, "text": "x" * 40_000} for n in range(200)]
    entries.insert(100, {"n": "huge", "text": "ab" * (5 * MIB // 2)})
    record = await commit(world.store, small, "answer-2", event(*entries, subpath="agent"))

    assert record.anchor == "answer-2"
    # Only a part with the huge entry may exceed the closing size by more than a line.
    assert sorted(part.raw > MIB + 50_000 for part in record.parts).count(True) == 1
    assert len(world.objects.parts()) == len(record.parts) <= 14
    assert await transcript(world.store, record) == {None: [{"n": "first"}], "agent": entries}


@pytest.mark.parametrize("damage", ["missing", "truncated", "flipped", "foreign"])
async def test_a_damaged_part_means_rebuild(world: World, damage: str) -> None:
    record = await world.claim()
    for n in range(3):
        record = await commit(
            world.store, record, f"answer-{n}", event({"n": n, "text": uuid.uuid4().hex * 20})
        )
    name = record.parts[1].name
    key = next(item for item in world.objects.parts() if item.endswith(name))
    content = world.objects.get(key)
    if damage == "missing":
        world.objects.remove(key)
    else:
        middle = len(content) // 2
        world.objects.put(
            key,
            {
                "truncated": content[:-1],
                "flipped": content[:middle]
                + bytes([content[middle] ^ 0x10])
                + content[middle + 1 :],
                "foreign": b"x" * len(content),
            }[damage],
        )

    with pytest.raises(HarnessTranscriptUnavailable):
        await transcript(world.store, record)

    invalidated = await world.store.invalidate(record)
    assert (invalidated.anchor, invalidated.parts, invalidated.epoch) == (None, (), record.epoch)
    assert world.objects.parts() == set()
    rebuilt = await commit(world.store, invalidated, "answer-9", event({"n": "rebuilt"}))
    assert await transcript(world.store, rebuilt) == {None: [{"n": "rebuilt"}]}


async def test_a_merge_with_a_missing_part_leaves_the_row(world: World) -> None:
    record = await world.claim()
    for n in range(15):
        record = await commit(world.store, record, f"answer-{n}", event({"n": n}))
    world.objects.remove(sorted(world.objects.parts())[0])
    with pytest.raises(HarnessTranscriptUnavailable):
        await commit(world.store, record, "answer-15", event({"n": 15}))
    assert await world.store.load(world.session_id) == record


async def test_rebind_follows_a_rotation(world: World) -> None:
    record = await commit(world.store, await world.claim(), "answer-1", event({"n": 1}))
    rebound = await world.store.rebind(record, world.next_session_id)
    assert rebound.harness_session_id == record.harness_session_id
    assert (rebound.epoch, rebound.anchor) == (record.epoch, "answer-1")
    assert await world.store.load(world.session_id) is None
    assert await world.store.load(world.next_session_id) == rebound
    assert await transcript(world.store, rebound) == {None: [{"n": 1}]}

    # The old session can start its own harness session, but not take this place.
    old = await world.claim()
    assert old.harness_session_id != rebound.harness_session_id
    with pytest.raises(StaleHarnessEpoch):
        await world.store.rebind(old, world.next_session_id)
    with pytest.raises(ValueError, match="another conversation"):
        await world.store.rebind(old, world.other_session_id)
    with pytest.raises(LookupError):
        await world.store.rebind(old, "missing-session")
    assert await world.store.load(world.session_id) == old


async def _delete_conversation(world: World) -> None:
    async with world.factory() as db:
        await delete_sessions_for_conversation(db, world.conversation_id)
        await delete_conversation(db, world.conversation_id)
        await db.commit()


async def _soft_delete_conversation(world: World) -> None:
    async with world.factory() as db:
        await set_conversation_status(db, world.conversation_id, "deleted")
        await db.commit()


async def _delete_provider(world: World) -> None:
    async with world.factory() as db:
        assert await delete_llm_provider(db, "claude")
        await db.commit()


async def _delete_user(world: World) -> None:
    async with world.factory() as db:
        await disable_user(db, OWNER, disabled_by="admin@example.com")
        await db.commit()
    async with world.factory() as db:
        await delete_user_data(
            db, OWNER, actor_email="admin@example.com", artifact_store=world.objects.store
        )
        await db.commit()


async def _delete_session(world: World) -> None:
    async with world.factory() as db:
        await db.execute(sa.delete(Session).where(Session.session_id == world.session_id))
        await db.commit()


async def _expire(world: World) -> None:
    async with world.factory() as db:
        await db.execute(
            sa.update(HarnessSessionRow)
            .where(HarnessSessionRow.session_id == world.session_id)
            .values(updated_at=datetime.now(UTC) - timedelta(days=30, minutes=1))
        )
        await db.commit()


@pytest.mark.parametrize(
    "remove",
    [
        _delete_conversation,
        _soft_delete_conversation,
        _delete_session,
        _delete_provider,
        _delete_user,
        _expire,
    ],
)
async def test_every_removal_takes_the_row_and_its_objects(
    world: World, remove: Callable[[World], Any]
) -> None:
    running = await commit(world.store, await world.claim(), "answer-1", event({"n": 1}))
    # Alice's session with the other provider in the other conversation, almost expired.
    kept = await commit(
        world.store,
        await world.claim(world.other_session_id, provider_id="claude-2"),
        "answer-1",
        event({"n": "kept"}),
    )
    async with world.factory() as db:
        await db.execute(
            sa.update(HarnessSessionRow)
            .where(HarnessSessionRow.session_id == world.other_session_id)
            .values(updated_at=datetime.now(UTC) - timedelta(days=29))
        )
        await db.commit()

    await remove(world)
    reconciler = HarnessSessionReconciler(world.factory, world.objects.store)
    # Several controllers run the pass at the same time.
    await asyncio.gather(*(reconciler.reconcile() for _ in range(3)))

    assert await world.store.load(world.session_id) is None
    left = {key.split("/")[1] for key in world.objects.listing()}
    if remove is _delete_user:
        assert left == set()
    else:
        assert left == {kept.harness_session_id}
        assert await transcript(world.store, kept) == {None: [{"n": "kept"}]}

    # An exchange that still runs cannot bring the session back.
    with pytest.raises(StaleHarnessEpoch):
        await commit(world.store, running, "answer-2", event({"n": 2}))
    await reconciler.reconcile()
    assert {key.split("/")[1] for key in world.objects.listing()} == left


async def test_cleanup_during_a_commit_keeps_the_written_part(world: World) -> None:
    record = await world.claim()
    for n in range(14):
        record = await commit(world.store, record, f"answer-{n}", event({"n": n}))
    reconciler = HarnessSessionReconciler(world.factory, world.objects.store)
    racing = world.interrupted(reconciler.reconcile)
    for n in range(14, 17):  # an append, a merge and an append
        record = await commit(racing, record, f"answer-{n}", event({"n": n}))
    await reconciler.reconcile()
    assert await transcript(world.store, record) == {None: [{"n": n} for n in range(17)]}
    assert len(world.objects.parts()) == len(record.parts) == 2


async def test_cleanup_removes_an_abandoned_part_after_the_grace_period(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = await commit(world.store, await world.claim(), "answer-1", event({"n": 1}))
    stored = world.objects.parts()

    async def crash() -> None:
        raise ConnectionResetError("controller lost")

    with pytest.raises(ConnectionResetError):
        await commit(world.interrupted(crash), record, "lost", event({"n": "lost"}))
    reconciler = HarnessSessionReconciler(world.factory, world.objects.store)
    await reconciler.reconcile()
    assert len(world.objects.parts()) == 2

    # Object stores do not let a test backdate an object, so the grace period moves.
    monkeypatch.setattr(harness_sessions, "ORPHAN_GRACE", timedelta(seconds=-5))
    await asyncio.gather(*(reconciler.reconcile() for _ in range(3)))
    assert world.objects.parts() == stored
    assert await transcript(world.store, record) == {None: [{"n": 1}]}


async def test_the_storage_inventory_ignores_transcripts(world: World) -> None:
    await commit(world.store, await world.claim(), "answer-1", event({"n": 1}))
    listing = world.objects.listing()
    report = await StorageInventoryService(
        session_factory=world.factory, artifact_store=world.objects.store
    ).run_once()
    assert (report.listed_bytes, report.orphan_objects, report.other) == (0, 0, {})
    assert world.objects.listing() == listing
    async with world.factory() as db:
        assert await db.scalar(sa.select(sa.func.count()).select_from(ArtifactRecordRow)) == 0
