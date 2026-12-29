"""Idempotent removal of retired inbox notification types, shared by bootstrap and Alembic."""

from __future__ import annotations

from typing import cast

from sqlalchemy import Connection, Table, delete

from cognis.store.models import InboxNotificationRow

# Agent replies to document comments used to stage this entry (kind ``agent_contact``, the kind
# that app contact still uses for "Message from ..."), so the title suffix identifies the type.
COMMENT_REPLY_TITLE_SUFFIX = " asks about your comment"


def retire_comment_reply_notifications(connection: Connection) -> int:
    """Delete every inbox entry an agent's comment reply staged; return the number removed."""
    inbox = cast(Table, InboxNotificationRow.__table__)
    result = connection.execute(
        delete(inbox).where(
            inbox.c.kind == "agent_contact",
            inbox.c.title.endswith(COMMENT_REPLY_TITLE_SUFFIX, autoescape=True),
        )
    )
    return result.rowcount
