"""Conversations get a topic icon and its source.

Revision ID: 222_conversation_icons
Revises: 221_package_release_source
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "222_conversation_icons"
down_revision = "221_package_release_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the icon columns; existing conversations start without an icon."""
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("conversations")}
    if "icon" not in columns:
        op.add_column("conversations", sa.Column("icon", sa.String(), nullable=True))
    if "icon_source" not in columns:
        op.add_column(
            "conversations",
            sa.Column("icon_source", sa.String(), nullable=False, server_default="unset"),
        )
    if "icon_claimed_at" not in columns:
        op.add_column(
            "conversations",
            sa.Column("icon_claimed_at", sa.TIMESTAMP(timezone=True), nullable=True),
        )


def downgrade() -> None:
    """Drop the icon columns; titles are unaffected."""
    op.drop_column("conversations", "icon_claimed_at")
    op.drop_column("conversations", "icon_source")
    op.drop_column("conversations", "icon")
