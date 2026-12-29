"""Remove agent credential grants whose credential exists in no store.

Revision ID: 233_remove_orphaned_credential_grants
Revises: 232_credential_store_operators
"""

from __future__ import annotations

from alembic import op

from cognis.store.credential_grant_cleanup import remove_orphaned_credential_grants

revision = "233_remove_orphaned_credential_grants"
down_revision = "232_credential_store_operators"
branch_labels = None
depends_on = None


def upgrade() -> None:
    remove_orphaned_credential_grants(op.get_bind())


def downgrade() -> None:
    """Removed grants pointed at no credential; there is nothing to restore."""
