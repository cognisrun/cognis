"""Add the agents that operate a vault connection without per-item approval.

Revision ID: 232_credential_store_operators
Revises: 231_credential_store_connections
"""

import sqlalchemy as sa
from alembic import op

revision = "232_credential_store_operators"
down_revision = "231_credential_store_connections"
branch_labels = None
depends_on = None

TABLE = "credential_store_operators"


def upgrade() -> None:
    bind = op.get_bind()
    # Startup bootstrap of a database still stamped earlier may have created it already.
    if TABLE in sa.inspect(bind).get_table_names():
        return
    op.create_table(
        TABLE,
        sa.Column(
            "connection_id",
            sa.String(),
            sa.ForeignKey("credential_store_connections.connection_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "agent_id",
            sa.String(),
            sa.ForeignKey("agents.agent_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("mode", sa.String(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.CheckConstraint(
            "mode IN ('read', 'read_write')", name="ck_credential_store_operators_mode"
        ),
    )
    op.create_index("ix_credential_store_operators_agent", TABLE, ["agent_id"])


def downgrade() -> None:
    op.drop_index("ix_credential_store_operators_agent", table_name=TABLE)
    op.drop_table(TABLE)
