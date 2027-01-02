"""Notes memory stores: one DuckDB artifact per (agent, person) and one profile per person.

A store is an ordinary Cognis artifact lineage, so it is listed in the person's
Library, can be trashed and restored, and falls under content lifecycle rules.
Every read and write runs through ``controller_sql``: statements execute in the
evaluation worker (no blocking I/O in the controller), and writes publish a new
revision under the lineage lock with a receipt per call.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa

from cognis.core.artifact_revisions import ContentActor
from cognis.core.data_sql import controller_sql
from cognis.models.artifact import MEMORY_AGENT_STORE_PURPOSE, MEMORY_PROFILE_STORE_PURPOSE
from cognis.providers.memory.notes import sql
from cognis.store.content_liveness import artifact_live_clause
from cognis.store.models import Agent, ArtifactRecordRow, User
from cognis.store.queries import get_artifact_lineage_head

logger = logging.getLogger(__name__)

# Rows per page of ``read_pages``. The SQL worker returns at most 24,000 bytes;
# a page of rendered section rows (a body of at most 600 characters, four bytes
# each in the worst case, plus id and kind) stays under it.
READ_PAGE_ROWS = 8


@dataclass(frozen=True, slots=True)
class StoreKey:
    """Which store: a person's notes with one agent, or the person's profile."""

    user_email: str
    agent_id: str | None

    @property
    def profile(self) -> bool:
        """Whether this is the person's profile, shared by their notes agents."""
        return self.agent_id is None

    @property
    def purpose(self) -> str:
        """Artifact purpose that identifies the store kind."""
        return MEMORY_PROFILE_STORE_PURPOSE if self.profile else MEMORY_AGENT_STORE_PURPOSE

    @property
    def actor(self) -> ContentActor:
        """The backend's own storage authority for exactly this store.

        It is keyed by (agent, person), never by the caller's conversation, so a
        store is in no project and is the person's own file (not the agent
        owner's). Whether the caller may use the agent is decided before the
        backend is called (turn admission, the import route).
        """
        return ContentActor(self.user_email, self.agent_id, None, None, memory_store=True)


class NotesStoreError(Exception):
    """A store operation failed; ``code`` is stable, ``message`` is for the model."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _StoreAlreadyExists(Exception):
    """Another call created the same store first."""


class NotesStores:
    """Locate, create, read and write notes stores."""

    def __init__(self, *, session_factory: Any, artifact_store: Any) -> None:
        self._factory = session_factory
        self._store = artifact_store

    async def head(self, key: StoreKey) -> str | None:
        """The current revision of ``key``'s store, or None when it has none."""
        async with self._factory() as db:
            return await _head(db, key)

    async def ensure(self, key: StoreKey) -> str:
        """The current revision of ``key``'s store, creating an empty store first."""
        existing = await self.head(key)
        if existing is not None:
            return existing

        async def claim(db: Any, artifact_id: str) -> None:
            # Serialize creators of one store on its owner row, then publish only
            # when nobody else created it first.
            if key.profile:
                owner = sa.select(User.email).where(User.email == key.user_email)
            else:
                owner = sa.select(Agent.agent_id).where(Agent.agent_id == key.agent_id)
            (await db.execute(owner.with_for_update())).scalar_one()
            if await _head(db, key, excluding=artifact_id) is not None:
                raise _StoreAlreadyExists

        try:
            created = await controller_sql(
                {"sql": sql.SCHEMA, "save_as": {"format": "duckdb"}},
                factory=self._factory,
                store=self._store,
                actor=key.actor,
                call_id=f"memory-store:{uuid.uuid4().hex}",
                save_purpose=key.purpose,
                on_save=claim,
            )
        except _StoreAlreadyExists:
            created = None
        if created is not None and created.is_error:
            raise NotesStoreError("memory_store_unavailable", _error_message(created.output))
        head = await self.head(key)
        if head is None:
            raise NotesStoreError("memory_store_unavailable", "The memory store was not created.")
        if created is not None:
            logger.info(
                "notes memory store created",
                extra={"extra_data": {"purpose": key.purpose, "agent_id": key.agent_id}},
            )
        return head

    async def read(
        self,
        key: StoreKey,
        statement: str,
        params: dict[str, Any] | None = None,
        *,
        partial: bool = False,
    ) -> list[dict[str, Any]]:
        """All rows of one read-only statement; none when the store does not exist yet.

        A result that the SQL worker cut short is an error, unless ``partial``:
        then the rows it returned are used as a best-first prefix (search and
        list results). Use ``read_pages`` for statements that may return more
        than one result holds and must be read whole.
        """
        head = await self.head(key)
        if head is None:
            return []
        return await self._read_head(key, head, statement, params, partial=partial)

    async def read_pages(
        self,
        key: StoreKey,
        statement: str,
        params: dict[str, Any] | None = None,
        *,
        page_rows: int = READ_PAGE_ROWS,
    ) -> list[dict[str, Any]]:
        """All rows of a totally ordered statement, read in pages of one store revision.

        ``page_rows`` must keep a page under the SQL worker's result limit; a page
        that is still cut short is an error.
        """
        head = await self.head(key)
        if head is None:
            return []
        rows: list[dict[str, Any]] = []
        paged = f"{statement} LIMIT {page_rows} OFFSET $page_offset::INTEGER"
        while True:
            page = await self._read_head(
                key, head, paged, {**(params or {}), "page_offset": len(rows)}
            )
            rows.extend(page)
            if len(page) < page_rows:
                return rows

    async def _read_head(
        self,
        key: StoreKey,
        head: str,
        statement: str,
        params: dict[str, Any] | None,
        *,
        partial: bool = False,
    ) -> list[dict[str, Any]]:
        result = await controller_sql(
            {"sources": {"s": head}, "sql": statement, "params": params or {}},
            factory=self._factory,
            store=self._store,
            actor=key.actor,
            read_only=True,
        )
        if result.is_error:
            raise _store_error(result.output)
        payload = json.loads(result.output)
        if payload.get("truncated") and not partial:
            raise NotesStoreError(
                "memory_result_too_large",
                "The memory read returned more than one result holds. Narrow it.",
            )
        rows: list[dict[str, Any]] = payload["rows"]
        return rows

    async def write(
        self,
        key: StoreKey,
        statements: list[str],
        params: dict[str, Any],
        *,
        call_id: str,
        commit: str,
    ) -> list[dict[str, Any]]:
        """Run ``statements`` in one transaction and publish the new revision.

        A failing statement (a budget or revision check) publishes nothing. When
        another write published first, the same statements run once more on the
        newer revision. Returns the rows of the last statement.
        """
        head = await self.ensure(key)
        result = await controller_sql(
            {
                "sources": {"s": head},
                "expected": {"s": head},
                "rebase": True,
                "sql": statements,
                "params": params,
                "commit": commit,
            },
            factory=self._factory,
            store=self._store,
            actor=key.actor,
            call_id=call_id,
        )
        if result.is_error:
            raise _store_error(result.output)
        rows: list[dict[str, Any]] = json.loads(result.output).get("rows", [])
        return rows


async def _head(db: Any, key: StoreKey, *, excluding: str | None = None) -> str | None:
    owner_agent = (
        ArtifactRecordRow.owner_agent_id.is_(None)
        if key.profile
        else ArtifactRecordRow.owner_agent_id == key.agent_id
    )
    query = (
        sa.select(sa.func.coalesce(ArtifactRecordRow.lineage_id, ArtifactRecordRow.artifact_id))
        .where(
            ArtifactRecordRow.purpose == key.purpose,
            ArtifactRecordRow.owner_email == key.user_email,
            owner_agent,
            artifact_live_clause(),
        )
        .order_by(ArtifactRecordRow.created_at, ArtifactRecordRow.artifact_id)
        .limit(1)
    )
    if excluding is not None:
        query = query.where(ArtifactRecordRow.artifact_id != excluding)
    lineage = await db.scalar(query)
    if lineage is None:
        return None
    head = await get_artifact_lineage_head(db, lineage)
    return head.artifact_id if head is not None else None


def _error_message(output: str) -> str:
    try:
        payload = json.loads(output)
    except ValueError:
        return output
    return str(payload.get("message") or payload.get("code") or output)


def _store_error(output: str) -> NotesStoreError:
    """Map a failed statement to its memory error; our checks raise ``code: message``."""
    if json.loads(output).get("code") == "conflict":
        return NotesStoreError(
            "memory_store_busy",
            "Other writes changed this memory at the same time. Nothing was saved; try again.",
        )
    message = _error_message(output)
    code, separator, detail = message.partition(": ")
    if separator and code.startswith("memory_"):
        return NotesStoreError(code, detail)
    return NotesStoreError("memory_store_error", message)
