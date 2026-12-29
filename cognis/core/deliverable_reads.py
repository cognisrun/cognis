"""Payload-independent authorization for individual and grouped document reads."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.artifact_access import readable_deliverable_ids
from cognis.core.content_refs import authorize_deliverable_access
from cognis.store.content_liveness import deliverable_readable_clause
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.document_people import person_may_read_document
from cognis.store.models import Conversation, DeliverableRow
from cognis.store.queries import get_conversation


@dataclass(frozen=True)
class AuthorizedDeliverableRead:
    """Authorized metadata and the existing missing-payload visibility policy."""

    row: DeliverableRow
    kind: Literal["owned", "reference", "project"]


async def readable_deliverables(
    session: AsyncSession,
    deliverable_ids: Sequence[str],
    caller_email: str,
    *,
    accessor_conversation_id: str | None = None,
    allow_unscoped_ref: bool = False,
    allow_project_reader: bool = True,
) -> dict[str, AuthorizedDeliverableRead]:
    """Apply the detail-read policy without loading bytes or retaining a DB lease.

    Timeline membership is not authority. Ordinary owner reads are resolved in
    bulk, whichever of the owner's conversations wrote them; task and project
    references use the existing access policy.
    The caller must finish the transaction before loading returned payloads.
    """
    ids = list(dict.fromkeys(deliverable_ids))
    if not ids:
        return {}
    from cognis.core.packages.privacy import within_personal_scope

    rows = {
        row.deliverable_id: row
        for row in await session.scalars(
            select(DeliverableRow).where(
                DeliverableRow.deliverable_id.in_(ids),
                deliverable_readable_clause(),
                within_personal_scope(DeliverableRow, caller_email),
            )
        )
    }
    if not rows:
        return {}
    # The owner, and the person whose conversation wrote the revision, read it whichever
    # kind of conversation that was.
    directly_owned = set(
        await session.scalars(
            select(DeliverableRow.deliverable_id)
            .outerjoin(Conversation, Conversation.conversation_id == DeliverableRow.conversation_id)
            .where(
                DeliverableRow.deliverable_id.in_(rows),
                DeliverableRow.step_run_id.is_(None),
                or_(
                    DeliverableRow.owner_email == caller_email,
                    Conversation.user_email == caller_email,
                ),
            )
        )
    )
    accessor_agent_id = None
    if accessor_conversation_id:
        accessor = await get_conversation(session, accessor_conversation_id)
        if accessor is not None and accessor.user_email == caller_email:
            accessor_agent_id = accessor.agent_id
    scoped_owned = {
        id
        for id, row in rows.items()
        if row.owner_email == caller_email and id not in directly_owned
    }
    scoped_readable = (
        await readable_deliverable_ids(
            session,
            sorted(scoped_owned),
            owner_email=caller_email,
            agent_id=accessor_agent_id,
            conversation_id=accessor_conversation_id,
        )
        if accessor_conversation_id and scoped_owned
        else set()
    )
    readable: dict[str, AuthorizedDeliverableRead] = {}
    for id in ids:
        row = rows.get(id)
        if row is None:
            continue
        if id in directly_owned:
            readable[id] = AuthorizedDeliverableRead(row, "owned")
            continue
        if accessor_conversation_id or allow_unscoped_ref:
            if accessor_conversation_id and row.owner_email == caller_email:
                if id in scoped_readable:
                    readable[id] = AuthorizedDeliverableRead(row, "reference")
                continue
            access = await authorize_deliverable_access(
                session,
                row,
                caller_email,
                accessor_conversation_id=accessor_conversation_id,
                accessor_agent_id=accessor_agent_id,
            )
            if access is not None:
                # The detail route previously fell through to explicit
                # sharing after a missing reference payload.
                project_readable = (
                    allow_project_reader
                    and row.owner_email != caller_email
                    and await person_may_read_document(session, row, caller_email)
                )
                readable[id] = AuthorizedDeliverableRead(
                    row, "project" if project_readable else "reference"
                )
                continue
        if (
            allow_project_reader
            and row.owner_email != caller_email
            and await person_may_read_document(session, row, caller_email)
        ):
            readable[id] = AuthorizedDeliverableRead(row, "project")
    return readable


class DeliverablePayloadUnavailable(Exception):
    """The caller may read the document, but its stored payload is missing."""


async def load_readable_document(
    session_factory: Any,
    artifact_store: Any,
    deliverable_id: str,
    caller_email: str,
    *,
    accessor_conversation_id: str | None = None,
    allow_unscoped_ref: bool = True,
    allow_project_reader: bool = True,
) -> DeliverableRow | None:
    """A person's read of one document by ID with its payload, or None when not found.

    The defaults are the live-view policy shared by ``/data``, ``/definition``,
    ``/events`` and the WebSocket ``watch_document``, so the same caller with the
    same accessor gets the same answer on every channel of one view. A reference
    read whose payload is missing is not found; any other missing payload raises
    :class:`DeliverablePayloadUnavailable`.
    """
    async with session_factory() as session:
        rows = await readable_deliverables(
            session,
            [deliverable_id],
            caller_email,
            accessor_conversation_id=accessor_conversation_id,
            allow_unscoped_ref=allow_unscoped_ref,
            allow_project_reader=allow_project_reader,
        )
    read = rows.get(deliverable_id)
    if read is None:
        return None
    try:
        await hydrate_deliverable_payload(read.row, artifact_store)
    except FileNotFoundError as exc:
        if read.kind == "reference":
            return None
        raise DeliverablePayloadUnavailable(deliverable_id) from exc
    return read.row
