"""Generated one-line descriptions of shell commands.

Revision ID: 251_command_descriptions
Revises: 250_vault_connection_writes
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "251_command_descriptions"
down_revision = "250_vault_connection_writes"
branch_labels = None
depends_on = None

_TABLE = "command_descriptions"


def upgrade() -> None:
    """Create the table unless a startup bootstrap already did."""
    if sa.inspect(op.get_bind()).has_table(_TABLE):
        return
    op.create_table(
        _TABLE,
        sa.Column(
            "conversation_id",
            sa.String(),
            sa.ForeignKey("conversations.conversation_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("call_id", sa.String(), primary_key=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
    )


def downgrade() -> None:
    """Drop the descriptions; views show the commands again."""
    op.drop_table(_TABLE)
