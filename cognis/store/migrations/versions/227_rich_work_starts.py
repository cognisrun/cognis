"""Bind board work-start idempotency keys to work they found in progress.

Revision ID: 227_rich_work_starts
Revises: 226_retire_comment_reply_notifications
"""

import sqlalchemy as sa
from alembic import op

revision = "227_rich_work_starts"
down_revision = "226_retire_comment_reply_notifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Startup bootstrap (create_all) of a database still stamped earlier may have made it.
    if sa.inspect(op.get_bind()).has_table("rich_work_starts"):
        return
    op.create_table(
        "rich_work_starts",
        sa.Column("start_id", sa.String(), primary_key=True),
        sa.Column("owner_email", sa.String(), nullable=False),
        sa.Column("lineage_id", sa.String(), nullable=False),
        sa.Column("work_item_id", sa.String(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
    )
    op.create_index("ix_rich_work_starts_owner_email", "rich_work_starts", ["owner_email"])


def downgrade() -> None:
    op.drop_index("ix_rich_work_starts_owner_email", table_name="rich_work_starts")
    op.drop_table("rich_work_starts")
