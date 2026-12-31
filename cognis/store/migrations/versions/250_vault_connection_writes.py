"""Vault connections can be opened for writing.

Every existing connection stays read-only until its owner changes it.

Revision ID: 250_vault_connection_writes
Revises: 249_external_agents
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "250_vault_connection_writes"
down_revision = "249_external_agents"
branch_labels = None
depends_on = None

_TABLE = "credential_store_connections"


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    """Add the columns unless a startup bootstrap already did."""
    existing = _columns()
    for column in (
        sa.Column("read_only", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("new_items_collection_id", sa.String(), nullable=True),
        sa.Column("writes", sa.Integer(), nullable=False, server_default="0"),
    ):
        if column.name not in existing:
            op.add_column(_TABLE, column)


def downgrade() -> None:
    """Drop the columns; an older controller only reads from vaults."""
    existing = _columns()
    for name in ("writes", "new_items_collection_id", "read_only"):
        if name in existing:
            op.drop_column(_TABLE, name)
