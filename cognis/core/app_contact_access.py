"""Recipient-facing projections of sender-owned app channel messages."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.artifact_inputs import is_deliverable_attachment
from cognis.core.document_people import revoked_person_refs
from cognis.store.content_liveness import artifact_mirror_is_readable, artifact_row_is_live
from cognis.store.models import (
    Agent,
    AppChannelDeliveryRow,
    ArtifactRecordRow,
    ChannelDeliveryOutboxRow,
    Conversation,
)


async def get_app_contact_attachment(
    session: AsyncSession, delivery_id: str, artifact_id: str, user_email: str
) -> ArtifactRecordRow | None:
    """Authorize one published attachment, not its lineage or the sender's workspace."""
    publication = await session.get(AppChannelDeliveryRow, delivery_id)
    if publication is None or publication.recipient_email != user_email:
        return None
    published = await published_attachment(session, publication, artifact_id)
    # Revoking the person in Library also closes the copies already delivered to them.
    if published is None or await revoked_person_refs(
        session, published.owner_email, user_email, [published.attachment]
    ):
        return None
    return published.artifact


@dataclass(frozen=True, slots=True)
class PublishedAttachment:
    """A file of a published message that its sender still has."""

    owner_email: str
    attachment: dict[str, Any]
    artifact: ArtifactRecordRow


async def published_attachment(
    session: AsyncSession, publication: AppChannelDeliveryRow, artifact_id: str
) -> PublishedAttachment | None:
    """Find a file of a message. The caller checks who asks and whether access was revoked."""
    outbox = await session.get(ChannelDeliveryOutboxRow, publication.delivery_id)
    if publication.published_at is None or outbox is None:
        return None
    attachment = next(
        (
            raw
            for raw in outbox.attachments_json or []
            if isinstance(raw, dict)
            and raw.get("artifact_id") == artifact_id
            # A sent deliverable is opened through document access, not as bytes.
            and not is_deliverable_attachment(raw)
        ),
        None,
    )
    if attachment is None:
        return None
    artifact = await session.get(ArtifactRecordRow, artifact_id)
    if (
        artifact is None
        or not artifact_row_is_live(artifact)
        or not await artifact_mirror_is_readable(session, artifact)
    ):
        return None
    if artifact.expires_at is not None:
        expires = artifact.expires_at
        expires = expires.replace(tzinfo=UTC) if expires.tzinfo is None else expires
        if expires <= datetime.now(UTC):
            return None
    return PublishedAttachment(outbox.user_email, attachment, artifact)


def app_contact_binding_id(conversation: Conversation) -> str | None:
    """Return the contact route (binding or one-shot delivery), never a grant."""
    value = (conversation.context_data or {}).get("app_contact_binding_id")
    return value if isinstance(value, str) and value else None


async def can_read_app_contact(
    session: AsyncSession, conversation: Conversation, user_email: str
) -> bool:
    """Require a published transport entitlement, not forgeable client metadata."""
    binding_id = app_contact_binding_id(conversation)
    if conversation.user_email != user_email or binding_id is None:
        return False
    return (
        await session.scalar(
            select(AppChannelDeliveryRow.delivery_id)
            .where(
                AppChannelDeliveryRow.recipient_email == user_email,
                AppChannelDeliveryRow.destination_conversation_id == conversation.conversation_id,
                func.coalesce(AppChannelDeliveryRow.binding_id, AppChannelDeliveryRow.delivery_id)
                == binding_id,
                AppChannelDeliveryRow.published_at.is_not(None),
            )
            .limit(1)
        )
    ) is not None


async def list_app_contact_agents(
    session: AsyncSession, user_email: str
) -> list[tuple[Agent, Conversation]]:
    """Return the newest published contact per agent, without granting agent use."""
    rows = (
        await session.execute(
            select(Agent, Conversation)
            .join(Conversation, Conversation.agent_id == Agent.agent_id)
            .where(
                Conversation.user_email == user_email,
                Conversation.status == "active",
                Conversation.context_data["app_contact_binding_id"].as_string().is_not(None),
                select(AppChannelDeliveryRow.delivery_id)
                .where(
                    AppChannelDeliveryRow.recipient_email == user_email,
                    AppChannelDeliveryRow.destination_conversation_id
                    == Conversation.conversation_id,
                    func.coalesce(
                        AppChannelDeliveryRow.binding_id, AppChannelDeliveryRow.delivery_id
                    )
                    == Conversation.context_data["app_contact_binding_id"].as_string(),
                    AppChannelDeliveryRow.published_at.is_not(None),
                )
                .exists(),
            )
            .order_by(Conversation.last_message_at.desc(), Conversation.conversation_id.desc())
        )
    ).all()
    seen: set[str] = set()
    result: list[tuple[Agent, Conversation]] = []
    for agent, conversation in rows:
        if agent.agent_id not in seen:
            seen.add(agent.agent_id)
            result.append((agent, conversation))
    return result
