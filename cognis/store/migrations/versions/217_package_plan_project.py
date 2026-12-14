"""Record on a package plan the project its new configuration is created in.

Revision ID: 217_package_plan_project
Revises: 216_skill_shares_and_store
"""

from alembic import op

from cognis.store.packages_schema import PLAN_PROJECT_COLUMN, ensure_package_plan_project

revision = "217_package_plan_project"
down_revision = "216_skill_shares_and_store"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ensure_package_plan_project(op.get_bind())


def downgrade() -> None:
    op.drop_column("package_plans", PLAN_PROJECT_COLUMN)
