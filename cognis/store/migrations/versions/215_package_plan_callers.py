"""Record on a package plan the caller it was computed for and the agent that applied it.

Revision ID: 215_package_plan_callers
Revises: 214_packages
"""

from alembic import op

from cognis.store.packages_schema import PLAN_CALLER_COLUMNS, ensure_package_plan_callers

revision = "215_package_plan_callers"
down_revision = "214_packages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ensure_package_plan_callers(op.get_bind())


def downgrade() -> None:
    for name in reversed(PLAN_CALLER_COLUMNS):
        op.drop_column("package_plans", name)
