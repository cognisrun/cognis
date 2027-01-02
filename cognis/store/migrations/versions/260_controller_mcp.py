"""MCP servers the controller lists and calls for their owner, and their tool catalogs.

Revision ID: 260_controller_mcp
Revises: 259_package_checks
"""

from __future__ import annotations

from alembic import op

from cognis.store.controller_mcp_schema import CATALOG_TABLE, HOST_COLUMN, ensure_controller_mcp

revision = "260_controller_mcp"
down_revision = "259_package_checks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the column and the table; startup bootstrap may already have done so."""
    ensure_controller_mcp(op.get_bind())


def downgrade() -> None:
    """Drop both; controller-hosted servers then look like unassigned executor servers."""
    op.drop_table(CATALOG_TABLE)
    table, column = HOST_COLUMN
    with op.batch_alter_table(table) as batch:
        batch.drop_column(column)
