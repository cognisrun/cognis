"""Latest results of the system checks of integration setups.

Revision ID: 259_package_checks
Revises: 258_model_grades_discovery
"""

from __future__ import annotations

from alembic import op

from cognis.store.packages_schema import CHECKS_TABLE, ensure_package_checks

revision = "259_package_checks"
down_revision = "258_model_grades_discovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the table; startup bootstrap may already have done so."""
    ensure_package_checks(op.get_bind())


def downgrade() -> None:
    """Drop the table; the next check run fills it again."""
    op.drop_table(CHECKS_TABLE)
