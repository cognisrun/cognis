"""Share skills with people, projects and the instance; mark package skills and dismissed app health.

Revision ID: 216_skill_shares_and_store
Revises: 215_package_plan_callers
"""

from alembic import op

from cognis.store.skill_shares_schema import (
    ADDED_COLUMNS,
    SKILL_PACKAGE_INDEX,
    SKILL_SHARES_TABLE,
    ensure_skill_shares_and_store,
)

revision = "216_skill_shares_and_store"
down_revision = "215_package_plan_callers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ensure_skill_shares_and_store(op.get_bind())


def downgrade() -> None:
    op.drop_table(SKILL_SHARES_TABLE)
    op.drop_index(SKILL_PACKAGE_INDEX, table_name="skills")
    for table, column, _ddl in reversed(ADDED_COLUMNS):
        op.drop_column(table, column)
