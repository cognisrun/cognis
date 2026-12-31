"""Harness session rows and their transcript parts (spec 17, "Session row").

The native transcript is a rebuildable cache. It is stored in zstd-compressed parts
in artifact storage under ``HARNESS_SESSIONS_NAMESPACE``. Those objects are not
artifacts and have no database record besides their harness session row.

A part is ASCII JSON Lines: an object is one transcript entry, and an array with one
element names the subpath (or null) of the entries after it. Every part starts with
such an array, so parts merge by concatenation.

A part is written first, outside any transaction; then one compare-and-set names
it in the row. A part that no row names is garbage, removed by its writer or by
the reconciler in ``cognis.core.invariants.harness_sessions``.
"""

from __future__ import annotations

import itertools
import uuid
from collections.abc import AsyncIterator, Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
import zstandard
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis import json_codec as json
from cognis.artifacts.store import ArtifactStore
from cognis.artifacts.streaming import storage_io
from cognis.logging import get_logger
from cognis.providers.llm.harness_contracts import (
    HARNESS_TRANSCRIPT_PART_BYTES,
    HarnessKind,
    HarnessTranscriptEvent,
)
from cognis.store.models import HarnessSessionRow, Session

logger = get_logger(__name__)

HARNESS_SESSIONS_NAMESPACE = "harness_sessions"
# A part is closed once it has this many raw bytes and is then final. Smaller ones
# collect at the tail until there are MAX_OPEN_PARTS of them, or a final part
# follows, and are then merged. So a transcript has at most
# raw_bytes / SEAL_PART_BYTES + MAX_OPEN_PARTS parts, and reading one needs memory
# for SEAL_PART_BYTES and its longest entry.
SEAL_PART_BYTES = 1024 * 1024
MAX_OPEN_PARTS = 16
_CONTENT_TYPE = "application/zstd"


class StaleHarnessEpoch(Exception):  # noqa: N818 - named after the spec's error
    """Another owner changed the harness session; nothing was written to the row."""


class HarnessTranscriptUnavailable(Exception):  # noqa: N818
    """A stored transcript part is missing or corrupt; rebuild the session."""


@dataclass(frozen=True)
class HarnessPart:
    """One stored part: its object name, stored bytes and raw bytes."""

    name: str
    size: int
    raw: int


# Inference keyword argument of a ``/v1`` request: its ``HarnessApiScope``.
HARNESS_API_SCOPE_KWARG = "cognis_harness_api_scope"


@dataclass(frozen=True)
class HarnessApiScope:
    """The ``/v1`` caller an API session belongs to."""

    user_email: str
    # The caller's API token or companion token, if the request had one.
    api_token_id: str | None
    # A client's session header: narrows the lookup, never proves a continuation.
    client_session: str | None


@dataclass(frozen=True)
class ApiContinuation:
    """What a ``/v1`` request continues: the history before its last answer, and that answer."""

    history_fingerprint: str
    answer_fingerprint: str


@dataclass(frozen=True)
class HarnessSessionRecord:
    """The row of one harness session as read or written last."""

    harness_session_id: str
    # A Cognis session, or ``api:<uuid>`` for a ``/v1`` caller.
    session_id: str
    # ``None`` for a ``/v1`` caller.
    conversation_id: str | None
    user_email: str
    provider_id: str
    harness: str
    model: str
    executor_id: str
    credential_fingerprint: str
    native_session_id: str | None
    native_version: str | None
    anchor: str | None
    # What the transcript was produced with; ``None`` before its first commit.
    config_fingerprint: str | None
    epoch: int
    revision: int
    parts: tuple[HarnessPart, ...]
    created_at: datetime
    updated_at: datetime
    api_token_id: str | None = None
    client_session: str | None = None
    # A ``/v1`` session that nobody holds: what it continues from.
    history_fingerprint: str | None = None
    answer_fingerprint: str | None = None


def _utc(value: datetime) -> datetime:
    """SQLite returns timestamps without their time zone."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _record(row: HarnessSessionRow) -> HarnessSessionRecord:
    return HarnessSessionRecord(
        harness_session_id=row.harness_session_id,
        session_id=row.session_id,
        conversation_id=row.conversation_id,
        user_email=row.user_email,
        provider_id=row.provider_id,
        harness=row.harness,
        model=row.model,
        executor_id=row.executor_id,
        credential_fingerprint=row.credential_fingerprint,
        native_session_id=row.native_session_id,
        native_version=row.native_version,
        anchor=row.anchor,
        config_fingerprint=row.config_fingerprint,
        epoch=row.epoch,
        revision=row.revision,
        parts=tuple(HarnessPart(**part) for part in row.parts),
        created_at=_utc(row.created_at),
        updated_at=_utc(row.updated_at),
        api_token_id=row.api_token_id,
        client_session=row.client_session,
        history_fingerprint=row.history_fingerprint,
        answer_fingerprint=row.answer_fingerprint,
    )


class HarnessSessionStore:
    """Own every transition of ``harness_sessions`` rows and their parts.

    Each write returns the new record; use it for the next write. A write whose
    record another owner superseded raises :class:`StaleHarnessEpoch`.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        artifact_store: ArtifactStore,
    ) -> None:
        self._session_factory = session_factory
        self._artifact_store = artifact_store

    async def load(self, session_id: str) -> HarnessSessionRecord | None:
        """Return the harness session of a Cognis session, if it has one."""
        async with self._session_factory() as db:
            row = await db.scalar(
                sa.select(HarnessSessionRow).where(HarnessSessionRow.session_id == session_id)
            )
            return None if row is None else _record(row)

    async def claim(
        self,
        session_id: str,
        *,
        provider_id: str,
        harness: HarnessKind | str,
        model: str,
        executor_id: str,
        credential_fingerprint: str,
        reset: bool = False,
        held: HarnessSessionRecord | None = None,
    ) -> HarnessSessionRecord:
        """Create the row, or take it over with the next epoch.

        Of claims that start from the same epoch exactly one wins; the others
        raise :class:`StaleHarnessEpoch`. Decide on the returned record, not on
        an earlier :meth:`load`. ``reset`` drops the anchor and the transcript;
        a change of provider, harness or credential always does, because a
        transcript never moves between accounts. An owner that claims again
        passes the record it ``held``: the claim then starts from that epoch, so
        an owner that another one replaced meanwhile gets :class:`StaleHarnessEpoch`
        instead of the session back.
        """
        values: dict[str, Any] = {
            "provider_id": provider_id,
            "harness": str(harness),
            "model": model,
            "executor_id": executor_id,
            "credential_fingerprint": credential_fingerprint,
            "updated_at": datetime.now(UTC),
        }
        current = held if held is not None else await self.load(session_id)
        if current is None:
            record = await self._create(session_id, values)
        else:
            reset = reset or (
                current.provider_id,
                current.harness,
                current.credential_fingerprint,
            ) != (provider_id, str(harness), credential_fingerprint)
            if reset:
                values |= _empty_transcript()
            async with self._session_factory() as db:
                record = await self._compare_and_set(
                    db,
                    current,
                    values | {"epoch": current.epoch + 1},
                    HarnessSessionRow.session_id == session_id,
                )
            if reset:
                await self._discard(current.harness_session_id, current.parts)
        logger.info(
            "harness session claimed",
            extra={
                "extra_data": {
                    "harness_session_id": record.harness_session_id,
                    "session_id": session_id,
                    "epoch": record.epoch,
                    "executor_id": executor_id,
                    "reset": reset,
                }
            },
        )
        return record

    async def create_api(
        self,
        scope: HarnessApiScope,
        *,
        provider_id: str,
        harness: HarnessKind | str,
        model: str,
        executor_id: str,
        credential_fingerprint: str,
    ) -> HarnessSessionRecord:
        """Create a new API session of a ``/v1`` caller; it continues nothing yet."""
        now = datetime.now(UTC)
        async with self._session_factory() as db:
            row = HarnessSessionRow(
                harness_session_id=str(uuid.uuid4()),
                session_id=f"api:{uuid.uuid4()}",
                conversation_id=None,
                user_email=scope.user_email,
                api_token_id=scope.api_token_id,
                client_session=scope.client_session,
                provider_id=provider_id,
                harness=str(harness),
                model=model,
                executor_id=executor_id,
                credential_fingerprint=credential_fingerprint,
                native_session_id=None,
                native_version=None,
                anchor=None,
                config_fingerprint=None,
                epoch=1,
                revision=0,
                parts=[],
                created_at=now,
                updated_at=now,
            )
            db.add(row)
            await db.commit()
            record = _record(row)
        logger.info(
            "harness API session created",
            extra={
                "extra_data": {
                    "harness_session_id": record.harness_session_id,
                    "session_id": record.session_id,
                }
            },
        )
        return record

    async def take_api(
        self,
        scope: HarnessApiScope,
        continuation: ApiContinuation,
        *,
        provider_id: str,
        harness: HarnessKind | str,
        credential_fingerprint: str,
        config_fingerprint: str,
    ) -> HarnessSessionRecord | None:
        """Take the caller's API session that ``continuation`` continues, if one does.

        Taking clears its fingerprints, so of requests from the same point exactly one
        gets it; the session is found again only after its next commit.
        """
        row = HarnessSessionRow
        conditions = [
            row.user_email == scope.user_email,
            row.api_token_id.is_not_distinct_from(scope.api_token_id),
            row.conversation_id.is_(None),
            row.provider_id == provider_id,
            row.harness == str(harness),
            row.credential_fingerprint == credential_fingerprint,
            row.config_fingerprint == config_fingerprint,
            row.history_fingerprint == continuation.history_fingerprint,
            row.answer_fingerprint == continuation.answer_fingerprint,
        ]
        if scope.client_session is not None:
            conditions.append(row.client_session == scope.client_session)
        async with self._session_factory() as db:
            found = (
                await db.scalars(
                    sa.select(row).where(*conditions).order_by(row.updated_at.desc()).limit(5)
                )
            ).all()
            candidates = [_record(item) for item in found]
        for candidate in candidates:
            try:
                async with self._session_factory() as db:
                    taken = await self._compare_and_set(
                        db,
                        candidate,
                        {
                            "history_fingerprint": None,
                            "answer_fingerprint": None,
                            "updated_at": datetime.now(UTC),
                        },
                        row.history_fingerprint == continuation.history_fingerprint,
                        row.answer_fingerprint == continuation.answer_fingerprint,
                    )
            except StaleHarnessEpoch:
                continue
            logger.info(
                "harness API session continued",
                extra={
                    "extra_data": {
                        "harness_session_id": taken.harness_session_id,
                        "session_id": taken.session_id,
                        "epoch": taken.epoch,
                    }
                },
            )
            return taken
        return None

    async def commit(
        self,
        record: HarnessSessionRecord,
        anchor: str,
        entries: Sequence[HarnessTranscriptEvent],
        *,
        native_session_id: str,
        native_version: str,
        config_fingerprint: str,
        continuation: ApiContinuation | None = None,
    ) -> HarnessSessionRecord:
        """Append ``entries`` to the transcript and move the anchor.

        ``config_fingerprint`` names the configuration the exchange ran with. A ``/v1``
        session passes its ``continuation``, which releases it for the next request.

        Raises :class:`HarnessTranscriptUnavailable` when a due merge finds a
        stored part missing or corrupt; the row is unchanged then.
        """
        parts = record.parts
        written: tuple[HarnessPart, ...] = ()
        replaced: tuple[HarnessPart, ...] = ()
        if any(event.entries for event in entries):
            written, replaced = await storage_io(self._write_parts, record, entries)
            parts = (*parts[: len(parts) - len(replaced)], *written)
        try:
            async with self._session_factory() as db:
                committed = await self._compare_and_set(
                    db,
                    record,
                    {
                        "anchor": anchor,
                        "config_fingerprint": config_fingerprint,
                        "native_session_id": native_session_id,
                        "native_version": native_version,
                        "parts": [asdict(item) for item in parts],
                        "revision": record.revision + 1,
                        "updated_at": datetime.now(UTC),
                        **(asdict(continuation) if continuation else {}),
                    },
                    HarnessSessionRow.revision == record.revision,
                )
        except StaleHarnessEpoch:
            # Only a definite refusal proves the new parts are garbage; after any
            # other failure the row may name them, and the reconciler decides.
            await self._discard(record.harness_session_id, written)
            raise
        await self._discard(record.harness_session_id, replaced)
        logger.debug(
            "harness transcript committed",
            extra={
                "extra_data": {
                    "harness_session_id": record.harness_session_id,
                    "epoch": record.epoch,
                    "parts": len(committed.parts),
                    "merged_parts": len(replaced),
                    "stored_bytes": sum(part.size for part in written),
                }
            },
        )
        return committed

    async def read_parts(
        self, record: HarnessSessionRecord
    ) -> AsyncIterator[tuple[str | None, bytes]]:
        """Yield the transcript as ``(subpath, bytes)`` for ``harness.transcript_part``.

        Concatenated per subpath the chunks are JSON Lines with one entry per line,
        in commit order. A chunk has at most ``HARNESS_TRANSCRIPT_PART_BYTES`` and
        can end inside a line. Raises :class:`HarnessTranscriptUnavailable`, also
        after some chunks, when a part is missing or corrupt, and when a later
        write replaced the parts of an outdated ``record``.
        """
        for part in record.parts:
            by_subpath = await storage_io(
                self._read_part_by_subpath, record.harness_session_id, part
            )
            for subpath, raw in by_subpath.items():
                for start in range(0, len(raw), HARNESS_TRANSCRIPT_PART_BYTES):
                    yield subpath, raw[start : start + HARNESS_TRANSCRIPT_PART_BYTES]

    async def invalidate(self, record: HarnessSessionRecord) -> HarnessSessionRecord:
        """Drop the anchor and the transcript; the next exchange rebuilds."""
        async with self._session_factory() as db:
            invalidated = await self._compare_and_set(
                db, record, _empty_transcript() | {"updated_at": datetime.now(UTC)}
            )
        await self._discard(record.harness_session_id, record.parts)
        logger.info(
            "harness session invalidated",
            extra={
                "extra_data": {
                    "harness_session_id": record.harness_session_id,
                    "epoch": record.epoch,
                    "parts": len(record.parts),
                }
            },
        )
        return invalidated

    async def rebind(
        self, record: HarnessSessionRecord, new_session_id: str
    ) -> HarnessSessionRecord:
        """Move the harness session to the Cognis session that replaced its own.

        A rotation stays in one conversation; any other target is a ``ValueError``.
        """
        try:
            async with self._session_factory() as db:
                conversation_id, _user_email = await _owner(db, new_session_id)
                if conversation_id != record.conversation_id:
                    raise ValueError(f"session {new_session_id} belongs to another conversation")
                rebound = await self._compare_and_set(
                    db,
                    record,
                    {"session_id": new_session_id, "updated_at": datetime.now(UTC)},
                )
        except IntegrityError:
            if await self.load(new_session_id) is None:
                raise
            raise StaleHarnessEpoch(
                f"session {new_session_id} already has a harness session"
            ) from None
        logger.info(
            "harness session rebound",
            extra={
                "extra_data": {
                    "harness_session_id": record.harness_session_id,
                    "session_id": new_session_id,
                    "epoch": record.epoch,
                }
            },
        )
        return rebound

    async def _create(self, session_id: str, values: dict[str, Any]) -> HarnessSessionRecord:
        try:
            async with self._session_factory() as db:
                conversation_id, user_email = await _owner(db, session_id)
                row = HarnessSessionRow(
                    harness_session_id=str(uuid.uuid4()),
                    session_id=session_id,
                    conversation_id=conversation_id,
                    user_email=user_email,
                    native_session_id=None,
                    native_version=None,
                    anchor=None,
                    config_fingerprint=None,
                    epoch=1,
                    revision=0,
                    parts=[],
                    created_at=values["updated_at"],
                    **values,
                )
                db.add(row)
                await db.commit()
                return _record(row)
        except IntegrityError:
            if await self.load(session_id) is None:
                raise
            raise StaleHarnessEpoch(f"session {session_id} was claimed meanwhile") from None

    @staticmethod
    async def _compare_and_set(
        db: AsyncSession,
        record: HarnessSessionRecord,
        values: dict[str, Any],
        *fences: sa.ColumnElement[bool],
    ) -> HarnessSessionRecord:
        """Update the row while ``record``'s epoch holds, and return it."""
        updated = await db.scalar(
            sa.update(HarnessSessionRow)
            .where(
                HarnessSessionRow.harness_session_id == record.harness_session_id,
                HarnessSessionRow.epoch == record.epoch,
                *fences,
            )
            .values(values)
            .returning(HarnessSessionRow)
        )
        if updated is None:
            raise StaleHarnessEpoch(
                f"harness session {record.harness_session_id} moved on from epoch {record.epoch}"
            )
        committed = _record(updated)
        await db.commit()
        return committed

    def _write_parts(
        self, record: HarnessSessionRecord, entries: Sequence[HarnessTranscriptEvent]
    ) -> tuple[tuple[HarnessPart, ...], tuple[HarnessPart, ...]]:
        """Store the new entries, merged with the open tail when it is due (blocking).

        Returns the new parts and the parts they replace. Nothing is deleted here,
        so a failure before the row switches loses nothing.
        """
        pieces = _pieces(_lines(entries))
        first = next(pieces)
        start = len(record.parts)
        while start and record.parts[start - 1].raw < SEAL_PART_BYTES:
            start -= 1
        tail = record.parts[start:]
        if not tail or (len(first) < SEAL_PART_BYTES and len(tail) + 1 < MAX_OPEN_PARTS):
            tail = ()
        stored = (self._read_part(record.harness_session_id, part) for part in tail)
        lines = itertools.chain.from_iterable(
            raw.splitlines(keepends=True) for raw in itertools.chain(stored, [first], pieces)
        )
        written = tuple(self._write_part(record.harness_session_id, raw) for raw in _pieces(lines))
        return written, tail

    def _write_part(self, harness_session_id: str, raw: bytes) -> HarnessPart:
        """Store one new part under a fresh name (blocking)."""
        stored = zstandard.ZstdCompressor(write_checksum=True).compress(raw)
        part = HarnessPart(name=f"{uuid.uuid4().hex}.jsonl.zst", size=len(stored), raw=len(raw))
        self._artifact_store.save(
            HARNESS_SESSIONS_NAMESPACE,
            harness_session_id,
            part.name,
            stored,
            _CONTENT_TYPE,
        )
        return part

    def _read_part_by_subpath(
        self, harness_session_id: str, part: HarnessPart
    ) -> dict[str | None, bytes]:
        """Entry lines of one part per subpath, each in commit order (blocking)."""
        lines: dict[str | None, list[bytes]] = {}
        subpath: str | None = None
        for line in self._read_part(harness_session_id, part).splitlines(keepends=True):
            if line.startswith(b"["):
                subpath = json.loads(line)[0]
            else:
                lines.setdefault(subpath, []).append(line)
        return {subpath: b"".join(found) for subpath, found in lines.items()}

    def _read_part(self, harness_session_id: str, part: HarnessPart) -> bytes:
        """Return the raw bytes of one part (blocking). Storage outages propagate."""
        unavailable = HarnessTranscriptUnavailable(
            f"transcript part of harness session {harness_session_id} is missing or corrupt"
        )
        try:
            stored, _content_type = self._artifact_store.load(
                HARNESS_SESSIONS_NAMESPACE, harness_session_id, part.name
            )
        except FileNotFoundError:
            raise unavailable from None
        if len(stored) != part.size:
            raise unavailable
        try:
            if zstandard.frame_content_size(stored) != part.raw:
                raise unavailable
            return zstandard.ZstdDecompressor().decompress(stored)
        except zstandard.ZstdError:
            raise unavailable from None

    async def _discard(self, harness_session_id: str, parts: Sequence[HarnessPart]) -> None:
        """Delete parts no row names any more; the reconciler retries failures."""
        for part in parts:
            try:
                await storage_io(
                    self._artifact_store.delete,
                    HARNESS_SESSIONS_NAMESPACE,
                    harness_session_id,
                    part.name,
                )
            except Exception:
                logger.warning(
                    "harness transcript part was not deleted",
                    extra={"extra_data": {"harness_session_id": harness_session_id}},
                    exc_info=True,
                )


def _lines(entries: Iterable[HarnessTranscriptEvent]) -> Iterator[bytes]:
    """Stored lines of the events: the subpath, then its entries."""
    for event in entries:
        if event.entries:
            for value in ([event.subpath], *event.entries):
                yield json.dumps(value, separators=(",", ":")).encode("ascii") + b"\n"


def _pieces(lines: Iterable[bytes]) -> Iterator[bytes]:
    """Join lines to parts that close at ``SEAL_PART_BYTES``; only the last is smaller."""
    subpath = b""
    piece: list[bytes] = []
    size = 0
    for line in lines:
        if line.startswith(b"["):
            subpath = line
        elif not piece:
            piece.append(subpath)
            size = len(subpath)
        piece.append(line)
        size += len(line)
        if size >= SEAL_PART_BYTES:
            yield b"".join(piece)
            piece, size = [], 0
    if piece:
        yield b"".join(piece)


def _empty_transcript() -> dict[str, Any]:
    """Row values that drop the anchor and every part."""
    return {
        "anchor": None,
        "config_fingerprint": None,
        "native_session_id": None,
        "native_version": None,
        "parts": [],
        "revision": HarnessSessionRow.revision + 1,
    }


async def _owner(db: AsyncSession, session_id: str) -> tuple[str, str]:
    """Conversation and user of a Cognis session; raises ``LookupError`` if unknown."""
    found = (
        await db.execute(
            sa.select(Session.conversation_id, Session.user_email).where(
                Session.session_id == session_id
            )
        )
    ).one_or_none()
    if found is None:
        raise LookupError(f"session {session_id} not found")
    return found[0], found[1]
