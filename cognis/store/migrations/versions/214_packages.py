"""Packages: installed versions, configurations, their ledger, claims and plans.

Revision ID: 214_packages
Revises: 213_project_agent_sharing
"""

from alembic import op

from cognis.store.packages_schema import PACKAGE_TABLES, ensure_packages

revision = "214_packages"
down_revision = "213_project_agent_sharing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ensure_packages(op.get_bind())


def downgrade() -> None:
    for name in reversed(PACKAGE_TABLES):
        op.drop_table(name)
