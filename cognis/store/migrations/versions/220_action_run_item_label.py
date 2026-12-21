"""Action runs keep what they acted on and which run they undo.

Revision ID: 220_action_run_item_label
Revises: 219_package_picks
"""

from alembic import op

from cognis.store.deliverable_actions_schema import ensure_deliverable_actions

revision = "220_action_run_item_label"
down_revision = "219_package_picks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ensure_deliverable_actions(op.get_bind())


def downgrade() -> None:
    op.drop_index("ix_deliverable_action_runs_undo_of", table_name="deliverable_action_runs")
    op.drop_column("deliverable_action_runs", "undo_of")
    op.drop_column("deliverable_action_runs", "item_label")
