"""The private notes on a document's items, with names for their authors.

Who may read them decides :func:`cognis.core.rich_data.item_notes_for`. A note keeps who wrote it
as an action does: an account here by its email address, and somebody on another instance by an
ID, which says nothing to anybody. Readers here get a name for the second. Readers on another
instance get one for everybody, because no email address leaves this instance.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.people import remote_people
from cognis.core.federation.profiles import public_accounts
from cognis.core.federation.text import MAX_NAME_LENGTH, clean_line
from cognis.core.rich_data import has_item_notes, item_note_authors, item_notes_for
from cognis.models.rich_data import DeliverableDataResponse
from cognis.store.models import Agent, DeliverableRow

_REMOTE = "federated:"


async def item_notes_shown(
    factory: async_sessionmaker[AsyncSession],
    document: DeliverableRow,
    response: DeliverableDataResponse,
    reader: str | None,
    *,
    outside: bool = False,
    origin: InstanceOrigin | None = None,
) -> DeliverableDataResponse:
    """Return the evaluated data with the notes as ``reader`` may have them.

    ``reader`` is how a note of theirs names them, and None for whoever gets no notes. They are
    ``outside`` when they are on another instance. Then ``origin``, the one of this instance,
    completes the handles of accounts here.
    """
    payload = document.rich_payload
    if reader is None or not has_item_notes(payload):
        return item_notes_for(payload, response, None)
    authors = item_note_authors(payload, response)
    remote = {author for author in authors if author.startswith(_REMOTE)}
    names: dict[str, tuple[str, str]] = {}
    if remote or (outside and authors):
        async with factory() as session:
            people = await remote_people(session, {who.removeprefix(_REMOTE) for who in remote})
            for principal_id, person in people.items():
                name = clean_line(person.display_name, MAX_NAME_LENGTH) or person.handle
                names[f"{_REMOTE}{principal_id}"] = name, person.handle
            if outside:
                names |= await public_accounts(session, authors - remote, origin)
                agents = await session.scalars(
                    select(Agent).where(Agent.agent_id.in_(authors - remote - names.keys()))
                )
                for agent in agents:
                    named = clean_line(agent.display_name or agent.name, MAX_NAME_LENGTH)
                    names[agent.agent_id] = named or "Agent", ""
    return item_notes_for(payload, response, reader, names, outside=outside)
