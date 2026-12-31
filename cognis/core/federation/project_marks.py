"""What a person here noted for themselves in projects of other instances (spec section 12).

How far they read a chat, which documents they starred, and whether a document may start its
custom views by itself. Nothing of it reaches the other instance. Of a document only its title
is kept, and only while it is starred, like the title of a document that was shared alone.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.federation.instances import dialect_insert
from cognis.store.federation_models import FederationInboundItemRow, FederationProjectMarkRow

_MAX_STARRED = 100


@dataclass(frozen=True, slots=True)
class DocumentChoices:
    """What the person decided about one document of a project."""

    starred: bool = False
    custom_views_allowed: bool = False


class ProjectMarks:
    """Owns ``federation_project_marks``, except for the time of the last result."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        """Whoever calls a method has checked that the person takes part in the project."""
        self._session_factory = session_factory

    async def read_until(self, item_id: str, chat_ids: Iterable[str]) -> Mapping[str, datetime]:
        """Return the time of the last message that the person saw, by chat."""
        row = FederationProjectMarkRow
        async with self._session_factory() as session:
            rows = await session.execute(
                select(row.remote_id, row.read_at).where(
                    row.item_id == item_id,
                    row.remote_id.in_(list(chat_ids)),
                    row.read_at.is_not(None),
                )
            )
            return {
                remote_id: _utc(read_at)
                for remote_id, read_at in rows.tuples()
                if read_at is not None
            }

    async def opened(self, item_id: str, chat_id: str) -> None:
        """Note that the other instance showed a chat to the person, who can now mark it."""
        row = FederationProjectMarkRow
        async with self._session_factory() as session:
            await session.execute(
                dialect_insert(session, row)
                .values(item_id=item_id, remote_id=chat_id)
                .on_conflict_do_nothing(index_elements=[row.item_id, row.remote_id])
            )
            await session.commit()

    async def mark_read(self, item_id: str, chat_id: str, seen: datetime) -> bool:
        """Note how far the person read a chat. An older time changes nothing.

        False when they never opened such a chat, so nothing is kept about it.
        """
        row = FederationProjectMarkRow
        async with self._session_factory() as session:
            if await session.get(row, (item_id, chat_id)) is None:
                return False
            await session.execute(
                update(row)
                .where(
                    row.item_id == item_id,
                    row.remote_id == chat_id,
                    or_(row.read_at.is_(None), row.read_at < _utc(seen)),
                )
                .values(read_at=_utc(seen))
                .execution_options(synchronize_session=False)
            )
            await session.commit()
        return True

    async def choices(self, item_id: str, document_id: str) -> DocumentChoices:
        """Return what the person decided about a document."""
        async with self._session_factory() as session:
            row = await session.get(FederationProjectMarkRow, (item_id, document_id))
        if row is None:
            return DocumentChoices()
        return DocumentChoices(row.starred, row.custom_views_allowed)

    async def choose(
        self, item_id: str, document_id: str, choices: DocumentChoices, title: str
    ) -> None:
        """Store what the person decided about a document, with the title that it has now."""
        row = FederationProjectMarkRow
        values = {
            "starred": choices.starred,
            "custom_views_allowed": choices.custom_views_allowed,
            "title": title if choices.starred else None,
        }
        async with self._session_factory() as session:
            await session.execute(
                dialect_insert(session, row)
                .values(item_id=item_id, remote_id=document_id, **values)
                .on_conflict_do_update(index_elements=[row.item_id, row.remote_id], set_=values)
            )
            await session.commit()

    async def starred(self, email: str, query: str) -> Sequence[tuple[str, str, str]]:
        """Return project, document and title of what the person starred in their projects."""
        row, item = FederationProjectMarkRow, FederationInboundItemRow
        where = [
            row.starred.is_(True),
            row.title.is_not(None),
            item.recipient_email == email,
            item.status == "accepted",
        ]
        if query.strip():
            where.append(row.title.icontains(query.strip(), autoescape=True))
        async with self._session_factory() as session:
            rows = await session.execute(
                select(row.item_id, row.remote_id, row.title)
                .join(item, item.item_id == row.item_id)
                .where(*where)
                .order_by(row.title, row.remote_id)
                .limit(_MAX_STARRED)
            )
            return [(project, document, title or "") for project, document, title in rows.tuples()]


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
