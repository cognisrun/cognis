"""Add apps from other Cognis instances (docs/specs/08-federation.md §13.2).

Nothing is offered until a publisher chooses it, so there is nothing to fill in.

Revision ID: 245_federation_packages
Revises: 244_federation_home_login
"""

from __future__ import annotations

from alembic import op

from cognis.store.federation_schema import (
    FEDERATION_PACKAGE_TABLES,
    REMOTE_SOURCE_COLUMN,
    ensure_federation_packages,
)

revision = "245_federation_packages"
down_revision = "244_federation_home_login"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the column and the tables; startup bootstrap may already have done so."""
    ensure_federation_packages(op.get_bind())


def downgrade() -> None:
    """Drop them. The Cognis before this one cannot load an app from another instance; it
    works again after the next upgrade, and what was offered has to be offered again."""
    for table in reversed(FEDERATION_PACKAGE_TABLES):
        op.drop_table(table)
    op.drop_column(*REMOTE_SOURCE_COLUMN[:2])
