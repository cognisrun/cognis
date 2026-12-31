"""Add A2A tasks and an agent's settings for remote people (docs/specs/08-federation.md §11).

Revision ID: 240_federation_a2a
Revises: 238_federation_retention
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from cognis.store.federation_schema import (
    FEDERATION_A2A_COLUMNS,
    FEDERATION_A2A_TABLES,
    ensure_federation_a2a,
)

revision = "240_federation_a2a"
down_revision = "238_federation_retention"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the table and columns; startup bootstrap may already have done so."""
    ensure_federation_a2a(op.get_bind())


def downgrade() -> None:
    """Drop them, and the events about tasks, which the older release cannot answer for."""
    op.execute(sa.text("DELETE FROM federation_outbox WHERE resource_type = 'a2a_task'"))
    for name in reversed(FEDERATION_A2A_TABLES):
        op.drop_table(name)
    for table, column, _ in FEDERATION_A2A_COLUMNS:
        op.drop_column(table, column)
