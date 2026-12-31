"""Keep retired usernames and the places of withdrawn items (docs/specs/08-federation.md §4.1, §8.3).

Revision ID: 238_federation_retention
Revises: 237_federation_sharing
"""

from __future__ import annotations

from alembic import op

from cognis.store.federation_schema import ensure_federation_retention

revision = "238_federation_retention"
down_revision = "237_federation_sharing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the table and the column; startup bootstrap may already have done so."""
    ensure_federation_retention(op.get_bind())


def downgrade() -> None:
    """Drop both. The older release gives retired usernames to new accounts again."""
    op.drop_column("federation_inbound_items", "place_until")
    op.drop_table("retired_usernames")
