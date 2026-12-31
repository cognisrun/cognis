"""Copies of the directories that trusted instances share (spec section 13.1).

A people search reads these copies, so what somebody types stays here. A copy holds the
names and bios of people who chose to be listed. It is read again every hour and counts for
a day, so whoever is not listed any more disappears here too.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from datetime import datetime

from prometheus_client import Counter
from sqlalchemy import ColumnElement, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.federation.events import DIRECTORY_PATH, MAX_DIRECTORY_BYTES, DirectoryPage
from cognis.core.federation.foreign_work import foreign_work
from cognis.core.federation.identity import InstanceOrigin, handle_origin, parse_handle
from cognis.core.federation.instances import as_utc, dialect_insert, ensure_instance, utc_now
from cognis.core.federation.people import DIRECTORY_LIFETIME
from cognis.core.federation.service import FederationRuntime, FederationService
from cognis.core.federation.text import MAX_BIO_LENGTH, MAX_NAME_LENGTH, clean_line
from cognis.core.federation.tokens import INSTANCE_SUBJECT
from cognis.core.federation.transport import FederationUnreachableError
from cognis.core.federation.wire import load_json_object
from cognis.logging import get_logger
from cognis.store.federation_models import FederationDirectoryEntryRow, FederationInstanceRow

logger = get_logger(__name__)

# How many people of one instance are kept, in the order in which it lists them.
MAX_LISTED_PEOPLE = 5_000
_CONCURRENT_READS = 8
# For a whole directory. One that sends its people slowly would otherwise hold up the others.
_READ_TIMEOUT_SECONDS = 300.0
_WRITE_BATCH = 500

DIRECTORY_READS = Counter(
    "cognis_federation_directory_reads_total",
    "Directories of trusted instances by the outcome of reading them",
    ["outcome"],
)

# Name and bio by username.
_People = dict[str, tuple[str, str | None]]


class DirectoryCopies:
    """Keeps a copy of the directory of every instance that this one trusts."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        federation: FederationService,
    ) -> None:
        """Asks nobody else, and nobody at all while federation is not active."""
        self._session_factory = session_factory
        self._federation = federation

    async def refresh(self) -> None:
        """Read every directory again and drop the copies that do not count any more.

        Run it every hour with a lease. An instance that does not answer keeps its copy
        until that is a day old, and does not delay the others.
        """
        state = await self._federation.policy.read()
        runtime = self._federation.runtime
        origins = [
            origin
            for origin in state.trusted
            if runtime is not None
            and origin != runtime.local.origin
            and state.shares_directory_with(origin)
        ]
        await self._drop(
            or_(
                FederationInstanceRow.origin.not_in(origins),
                FederationInstanceRow.directory_read_at <= utc_now() - DIRECTORY_LIFETIME,
            )
        )
        if runtime is None:
            return
        places = asyncio.Semaphore(_CONCURRENT_READS)

        async def refresh(origin: InstanceOrigin) -> None:
            async with places:
                await self._refresh(runtime, origin)

        async with asyncio.TaskGroup() as reads:
            for origin in origins:
                reads.create_task(refresh(origin))

    async def _refresh(self, runtime: FederationRuntime, origin: InstanceOrigin) -> None:
        read_at = utc_now()
        try:
            async with asyncio.timeout(_READ_TIMEOUT_SECONDS):
                people = await self._read(runtime, origin)
        except (FederationUnreachableError, TimeoutError):
            outcome = "failed"
        else:
            if people is None:
                outcome = "not_shared"
                await self._drop(FederationInstanceRow.origin == origin)
            else:
                outcome = "ok"
                await self._replace(origin, people, read_at)
        DIRECTORY_READS.labels(outcome=outcome).inc()

    async def _read(self, runtime: FederationRuntime, origin: InstanceOrigin) -> _People | None:
        """Read a whole directory. None if the instance does not share it with this one.

        Raises :class:`FederationUnreachableError`, also for an answer that nobody honest
        gives. A directory that was read only in part is not used.
        """
        people: _People = {}
        target = DIRECTORY_PATH
        while len(people) < MAX_LISTED_PEOPLE:
            # Again for every page, because trust can end at any time.
            if not (await self._federation.policy.read()).shares_directory_with(origin):
                return None
            answer = await runtime.client.request(
                origin,
                "GET",
                target,
                subject=INSTANCE_SUBJECT,
                headers={"Accept": "application/json"},
                max_response_bytes=MAX_DIRECTORY_BYTES,
            )
            # Trust ended there, federation is off or blocked, or its Cognis has no directory.
            if answer.status in (401, 404):
                return None
            if answer.status != 200:
                raise FederationUnreachableError
            try:
                last = await foreign_work(
                    INSTANCE_SUBJECT, origin, _add_people, people, answer.body, origin
                )
            except ValueError:
                raise FederationUnreachableError from None
            if last is None:
                return people
            target = f"{DIRECTORY_PATH}?after={last}"
        logger.warning(
            "A directory has more people than are kept",
            extra={"extra_data": {"instance": origin, "kept": MAX_LISTED_PEOPLE}},
        )
        return dict(list(people.items())[:MAX_LISTED_PEOPLE])

    async def _replace(self, origin: InstanceOrigin, people: _People, read_at: datetime) -> None:
        """Make the copy equal to what was read."""
        entry = FederationDirectoryEntryRow
        async with self._session_factory() as session:
            # Locks the instance, so another controller cannot write its copy meanwhile.
            instance_id = await ensure_instance(session, origin)
            instance = await session.get(FederationInstanceRow, instance_id, populate_existing=True)
            assert instance is not None
            state = await self._federation.policy.read_in(session)
            if not state.shares_directory_with(origin):
                return
            if instance.directory_read_at is not None and (
                as_utc(instance.directory_read_at) > read_at
            ):
                return
            stored = {
                username: (name, bio)
                for username, name, bio in (
                    await session.execute(
                        select(entry.username, entry.display_name, entry.bio).where(
                            entry.instance_id == instance_id
                        )
                    )
                ).tuples()
            }
            for usernames in _batches(stored.keys() - people.keys()):
                await session.execute(
                    delete(entry).where(
                        entry.instance_id == instance_id, entry.username.in_(usernames)
                    )
                )
            changed = {name for name in people if stored.get(name) != people[name]}
            for usernames in _batches(changed):
                insert = dialect_insert(session, entry).values(
                    [
                        {
                            "instance_id": instance_id,
                            "username": username,
                            "display_name": people[username][0],
                            "bio": people[username][1],
                        }
                        for username in usernames
                    ]
                )
                await session.execute(
                    insert.on_conflict_do_update(
                        index_elements=["instance_id", "username"],
                        set_={
                            "display_name": insert.excluded.display_name,
                            "bio": insert.excluded.bio,
                        },
                    )
                )
            instance.directory_read_at = read_at
            await session.commit()

    async def _drop(self, which: ColumnElement[bool]) -> None:
        """Drop the copies of these instances."""
        instance = FederationInstanceRow
        copies = select(instance.instance_id).where(instance.directory_read_at.is_not(None), which)
        async with self._session_factory() as session:
            instance_ids = (await session.scalars(copies.with_for_update())).all()
            if not instance_ids:
                return
            await session.execute(
                delete(FederationDirectoryEntryRow).where(
                    FederationDirectoryEntryRow.instance_id.in_(instance_ids)
                )
            )
            await session.execute(
                update(instance)
                .where(instance.instance_id.in_(instance_ids))
                .values(directory_read_at=None)
            )
            await session.commit()


def _add_people(people: _People, body: bytes, origin: InstanceOrigin) -> str | None:
    """Add the people of one page, and return the last one if another page follows.

    Raises ``ValueError`` for people of another instance, and for a page that adds nobody
    new, which could go on for ever.
    """
    page = DirectoryPage.model_validate(load_json_object(body))
    last = None
    for profile in page.people:
        handle = parse_handle(profile.handle)
        if handle_origin(handle) != origin or handle.username in people:
            raise ValueError("The directory lists somebody who does not belong there")
        last = handle.username
        people[last] = (
            clean_line(profile.display_name, MAX_NAME_LENGTH) or last,
            clean_line(profile.bio or "", MAX_BIO_LENGTH) or None,
        )
    if not page.more:
        return None
    if last is None:
        raise ValueError("An empty page is not followed by another one")
    return last


def _batches(usernames: Collection[str]) -> list[list[str]]:
    ordered = sorted(usernames)
    return [ordered[start : start + _WRITE_BATCH] for start in range(0, len(ordered), _WRITE_BATCH)]
