"""Add the federation instance, outbox and intake tables (docs/specs/08-federation.md §14.4).

Revision ID: 236_federation_core
Revises: 235_user_profiles
"""

from __future__ import annotations

from alembic import op

from cognis.store.federation_schema import FEDERATION_CORE_TABLES, ensure_federation_core

revision = "236_federation_core"
down_revision = "235_user_profiles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the tables; startup bootstrap may already have done so."""
    ensure_federation_core(op.get_bind())


def downgrade() -> None:
    """Drop the tables. They hold observations and pending notices, no authority."""
    for name in reversed(FEDERATION_CORE_TABLES):
        op.drop_table(name)
