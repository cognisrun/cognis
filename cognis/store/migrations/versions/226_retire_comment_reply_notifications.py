"""Remove the inbox entries agent comment replies used to stage.

Revision ID: 226_retire_comment_reply_notifications
Revises: 225_controller_instance_role
"""

from __future__ import annotations

from alembic import op

from cognis.store.inbox_retirement import retire_comment_reply_notifications

revision = "226_retire_comment_reply_notifications"
down_revision = "225_controller_instance_role"
branch_labels = None
depends_on = None


def upgrade() -> None:
    retire_comment_reply_notifications(op.get_bind())


def downgrade() -> None:
    """Deleted notifications cannot be restored."""
