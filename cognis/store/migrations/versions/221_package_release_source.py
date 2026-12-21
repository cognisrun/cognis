"""Record the artifact an instance release was published from (its package source).

Revision ID: 221_package_release_source
Revises: 220_action_run_item_label
"""

from alembic import op

from cognis.store.packages_schema import RELEASE_SOURCE_COLUMN, ensure_package_release_source

revision = "221_package_release_source"
down_revision = "220_action_run_item_label"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ensure_package_release_source(op.get_bind())


def downgrade() -> None:
    op.drop_column("package_versions", RELEASE_SOURCE_COLUMN)
