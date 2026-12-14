"""Publish and install packages inside an instance.

Release columns on ``package_versions``, the release binding on ``package_plans``,
and the ``package_publishers``, ``package_release_skills``, ``package_audiences``
and ``package_fences`` tables.

Revision ID: 218_package_publishing
Revises: 217_package_plan_project
"""

from alembic import op

from cognis.store.package_publishing_schema import (
    ADDED_COLUMNS,
    PUBLISHING_TABLES,
    ensure_package_publishing,
)

revision = "218_package_publishing"
down_revision = "217_package_plan_project"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ensure_package_publishing(op.get_bind())


def downgrade() -> None:
    for name in reversed(PUBLISHING_TABLES):
        op.drop_table(name)
    for table, column, _ddl in reversed(ADDED_COLUMNS):
        op.drop_column(table, column)
