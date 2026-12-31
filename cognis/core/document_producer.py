"""Which of a person's own conversations produced a document."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.a2a_remote import is_remote_agent_conversation
from cognis.core.app_contact_access import app_contact_binding_id
from cognis.core.document_chat_policy import outside_chat_read_only
from cognis.store.models import (
    ArtifactRecordRow,
    Conversation,
    DeliverableRow,
    Session,
    StepRun,
)


@dataclass(frozen=True, slots=True)
class DocumentProducer:
    """The conversation behind a document and, when recorded, the session in it."""

    conversation_id: str
    session_id: str | None


async def own_document_producer(
    db: AsyncSession, *, user_email: str, content_ref: str
) -> DocumentProducer | None:
    """Return the caller's active conversation behind ``content_ref``, or None.

    The caller has already authorized reading the document. Somebody else's
    producer conversation is never returned, whoever may read the document.
    """
    conversation_id: str | None = None
    session_id: str | None = None
    if content_ref.startswith("dlv_"):
        document = await db.get(DeliverableRow, content_ref)
        if document is None:
            return None
        conversation_id = document.conversation_id
        session_id = document.session_id
        if document.step_run_id:
            step = await db.get(StepRun, document.step_run_id)
            if step is not None:
                session_id = session_id or step.session_id
                conversation_id = conversation_id or step.conversation_id
    else:
        artifact = await db.get(ArtifactRecordRow, content_ref)
        if artifact is None:
            return None
        conversation_id = artifact.conversation_id
        session_id = artifact.session_id
    session = await db.get(Session, session_id) if session_id else None
    if session is not None:
        conversation_id = conversation_id or session.conversation_id
    row = await db.get(Conversation, conversation_id) if conversation_id else None
    if (
        row is None
        or row.user_email != user_email
        or row.status in {"deleted", "archived"}
        or is_remote_agent_conversation(row)
        or app_contact_binding_id(row)
        or outside_chat_read_only(row) is not None
    ):
        return None
    return DocumentProducer(
        conversation_id=row.conversation_id,
        session_id=session.session_id
        if session is not None and session.conversation_id == row.conversation_id
        else None,
    )
