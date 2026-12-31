"""Add short handles and shared directories (docs/specs/08-federation.md §4.4, §13).

Nobody is listed and nobody claims a short handle until they choose to, so there is
nothing to fill in.

Revision ID: 241_federation_directory
Revises: 240_federation_a2a
"""

from __future__ import annotations

from alembic import op

from cognis.store.federation_schema import (
    FEDERATION_DIRECTORY_COLUMNS,
    FEDERATION_DIRECTORY_TABLE,
    SHORT_HANDLE_INDEX,
    ensure_federation_directory,
)

revision = "241_federation_directory"
down_revision = "240_federation_a2a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the columns and the table; startup bootstrap may already have done so."""
    ensure_federation_directory(op.get_bind())


def downgrade() -> None:
    """Drop them. A later upgrade lists nobody, and short handles have to be claimed again."""
    op.drop_table(FEDERATION_DIRECTORY_TABLE)
    op.drop_index(SHORT_HANDLE_INDEX, table_name="federated_principals")
    for table, name in reversed(FEDERATION_DIRECTORY_COLUMNS):
        op.drop_column(table, name)
