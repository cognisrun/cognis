"""Let an installed app publish one short status line for the dashboard.

Revision ID: 223_package_status_line
Revises: 222_conversation_icons
"""

from alembic import op

from cognis.store.packages_schema import STATUS_LINE_COLUMN, ensure_package_status_line

revision = "223_package_status_line"
down_revision = "222_conversation_icons"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ensure_package_status_line(op.get_bind())


def downgrade() -> None:
    op.drop_column(*STATUS_LINE_COLUMN)
