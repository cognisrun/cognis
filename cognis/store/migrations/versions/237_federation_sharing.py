"""Add remote people, grants, incoming items and blocks (docs/specs/08-federation.md §14.4).

Revision ID: 237_federation_sharing
Revises: 236_federation_core
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from cognis.store.federation_schema import (
    FEDERATION_SHARING_COLUMNS,
    FEDERATION_SHARING_TABLES,
    ensure_federation_sharing,
)

revision = "237_federation_sharing"
down_revision = "236_federation_core"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the tables; startup bootstrap may already have done so."""
    ensure_federation_sharing(op.get_bind())


def downgrade() -> None:
    """Drop the tables, which ends every grant, and the notices the older release cannot send."""
    op.execute(sa.text("DELETE FROM federation_outbox WHERE resource_type LIKE '%_decline'"))
    for name in reversed(FEDERATION_SHARING_TABLES):
        op.drop_table(name)
    for table, column, _ in FEDERATION_SHARING_COLUMNS:
        op.drop_column(table, column)
