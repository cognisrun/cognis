"""Add what a person decides about an incoming item for themselves (docs/specs/08-federation.md §10.2).

Nothing is starred, and no custom view may run by itself where the browser does not contain it,
until the person says so.

Revision ID: 246_federation_item_choices
Revises: 245_federation_packages
"""

from __future__ import annotations

from alembic import op

from cognis.store.federation_schema import (
    FEDERATION_ITEM_CHOICES,
    ensure_federation_item_choices,
)

revision = "246_federation_item_choices"
down_revision = "245_federation_packages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the columns; startup bootstrap may already have done so."""
    ensure_federation_item_choices(op.get_bind())


def downgrade() -> None:
    """Drop them. A later upgrade starts without stars, and asks again."""
    for table, name, _ in reversed(FEDERATION_ITEM_CHOICES):
        op.drop_column(table, name)
