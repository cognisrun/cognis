"""Record the documents the person picked in a published package's form fields.

Revision ID: 219_package_picks
Revises: 218_package_publishing
"""

from alembic import op

from cognis.store.packages_schema import PICK_COLUMNS, ensure_package_picks

revision = "219_package_picks"
down_revision = "218_package_publishing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ensure_package_picks(op.get_bind())


def downgrade() -> None:
    for table, column in PICK_COLUMNS:
        op.drop_column(table, column)
