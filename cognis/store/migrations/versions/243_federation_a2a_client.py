"""Add messages to agents of other instances (docs/specs/08-federation.md §11.4).

Revision ID: 243_federation_a2a_client
Revises: 242_federated_channels
"""

from __future__ import annotations

from alembic import op

from cognis.store.federation_schema import (
    FEDERATION_A2A_CLIENT_COLUMNS,
    FEDERATION_A2A_CLIENT_TABLES,
    ensure_federation_a2a_client,
)

revision = "243_federation_a2a_client"
down_revision = "242_federated_channels"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the table and column; startup bootstrap may already have done so."""
    ensure_federation_a2a_client(op.get_bind())


def downgrade() -> None:
    """Drop them. Work that still runs elsewhere ends there without a reader."""
    for name in reversed(FEDERATION_A2A_CLIENT_TABLES):
        op.drop_table(name)
    for table, column, _ in FEDERATION_A2A_CLIENT_COLUMNS:
        op.drop_column(table, column)
