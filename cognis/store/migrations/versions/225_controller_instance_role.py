"""Record each controller incarnation's process role in the directory.

API processes find the worker processes that evaluate Rich data and render documents
through this column.

Revision ID: 225_controller_instance_role
Revises: 224_work_item_links
"""

import sqlalchemy as sa
from alembic import op

revision = "225_controller_instance_role"
down_revision = "224_work_item_links"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Startup bootstrap of a database still stamped earlier may have added it already.
    columns = {
        item["name"] for item in sa.inspect(op.get_bind()).get_columns("controller_instances")
    }
    if "process_role" not in columns:
        op.add_column("controller_instances", sa.Column("process_role", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("controller_instances", "process_role")
