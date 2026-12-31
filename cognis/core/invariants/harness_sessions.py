"""Harness session rows and transcript objects stay within their lifetime (spec 17).

Deleting a user, provider or conversation row cascades to its harness sessions,
and a soft-deleted conversation drops them in the same transaction
(``queries.set_conversation_status``). This pass removes rows unused for
``RETENTION``, rows of chats whose Cognis session is gone (``/v1`` sessions have
none, so the session is no foreign key), and the objects no row names. Controllers may run it at the same
time: every deletion is idempotent.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.artifacts.store import ArtifactStore, StoredObject
from cognis.artifacts.streaming import storage_io
from cognis.providers.llm.harness.sessions import HARNESS_SESSIONS_NAMESPACE
from cognis.store.models import Conversation, HarnessSessionRow, Session

logger = logging.getLogger(__name__)

RETENTION = timedelta(days=30)
# A running exchange has written a part and not yet committed it.
ORPHAN_GRACE = timedelta(hours=1)
_BATCH = 500


class HarnessSessionReconciler:
    """One pass over all harness session rows and stored transcript objects."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        artifact_store: ArtifactStore,
    ) -> None:
        self._session_factory = session_factory
        self._artifact_store = artifact_store

    async def reconcile(self) -> None:
        """Remove expired rows, then the objects that no row names."""
        rows = await self._remove_rows()
        sessions, parts = await self._remove_objects()
        if rows or sessions or parts:
            logger.info(
                "harness sessions reconciled rows=%d object_directories=%d parts=%d",
                rows,
                sessions,
                parts,
            )

    async def _remove_rows(self) -> int:
        deleted_conversations = sa.select(Conversation.conversation_id).where(
            Conversation.status == "deleted"
        )
        async with self._session_factory() as db:
            removed = await db.scalars(
                sa.delete(HarnessSessionRow)
                .where(
                    sa.or_(
                        HarnessSessionRow.updated_at < datetime.now(UTC) - RETENTION,
                        HarnessSessionRow.conversation_id.in_(deleted_conversations),
                        sa.and_(
                            HarnessSessionRow.conversation_id.is_not(None),
                            ~sa.exists().where(Session.session_id == HarnessSessionRow.session_id),
                        ),
                    )
                )
                .returning(HarnessSessionRow.harness_session_id)
            )
            count = len(removed.all())
            await db.commit()
        return count

    async def _remove_objects(self) -> tuple[int, int]:
        # List before reading rows: a row is committed before its first object is
        # written and IDs are never reused, so a listed directory without a row
        # has no writer that could still commit it.
        stored = await storage_io(self._list)
        cutoff = datetime.now(UTC) - ORPHAN_GRACE
        sessions = parts = 0
        ids = sorted(stored)
        for start in range(0, len(ids), _BATCH):
            batch = ids[start : start + _BATCH]
            async with self._session_factory() as db:
                found = await db.execute(
                    sa.select(HarnessSessionRow.harness_session_id, HarnessSessionRow.parts).where(
                        HarnessSessionRow.harness_session_id.in_(batch)
                    )
                )
                named = {row_id: {part["name"] for part in listed} for row_id, listed in found}
            for harness_session_id in batch:
                if harness_session_id not in named:
                    sessions += await self._delete(harness_session_id, None)
                    continue
                for name, item in stored[harness_session_id]:
                    # The sidecar belongs to the artifact backend, not to a part.
                    if (
                        name != ".metadata.json"
                        and name not in named[harness_session_id]
                        and item.modified_at < cutoff
                    ):
                        parts += await self._delete(harness_session_id, name)
        return sessions, parts

    def _list(self) -> dict[str, list[tuple[str, StoredObject]]]:
        """Stored objects of the namespace by harness session ID (blocking)."""
        stored: dict[str, list[tuple[str, StoredObject]]] = defaultdict(list)
        for item in self._artifact_store.iter_objects(HARNESS_SESSIONS_NAMESPACE):
            harness_session_id, _, name = item.key.partition("/")[2].partition("/")
            stored[harness_session_id].append((name, item))
        return dict(stored)

    async def _delete(self, harness_session_id: str, name: str | None) -> int:
        """Delete one object, or the whole directory; a failure waits for the next pass."""
        try:
            if name is None:
                await storage_io(
                    self._artifact_store.delete_object,
                    HARNESS_SESSIONS_NAMESPACE,
                    harness_session_id,
                )
            else:
                await storage_io(
                    self._artifact_store.delete,
                    HARNESS_SESSIONS_NAMESPACE,
                    harness_session_id,
                    name,
                )
        except Exception:
            logger.warning(
                "harness transcript cleanup failed harness_session_id=%s",
                harness_session_id,
                exc_info=True,
            )
            return 0
        return 1
