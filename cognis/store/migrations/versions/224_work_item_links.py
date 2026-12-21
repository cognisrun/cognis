"""Tasks record where their work started and the external item it is about.

Managed conversation links record the external item too; their origin is the
controller conversation they already store.

Revision ID: 224_work_item_links
Revises: 223_package_status_line
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "224_work_item_links"
down_revision = "223_package_status_line"
branch_labels = None
depends_on = None

_TASK_COLUMNS = (
    "origin_type",
    "origin_id",
    "origin_anchor",
    "external_system",
    "external_key",
    "external_url",
    "external_title",
)
_LINK_COLUMNS = ("external_system", "external_key", "external_url", "external_title")
_INDEXES = (
    ("ix_tasks_owner_origin", "tasks", ("created_by", "origin_type", "origin_id")),
    ("ix_tasks_owner_external_key", "tasks", ("created_by", "external_key")),
    (
        "ix_managed_conversation_links_owner_external_key",
        "managed_conversation_links",
        ("user_email", "external_key"),
    ),
)


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {str(index["name"]) for index in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    """Add nullable link columns; existing work has no recorded origin or external item."""
    for table, names in (("tasks", _TASK_COLUMNS), ("managed_conversation_links", _LINK_COLUMNS)):
        existing = _columns(table)
        for name in names:
            if name not in existing:
                column_type = (
                    sa.Text() if name in {"external_url", "external_title"} else sa.String()
                )
                op.add_column(table, sa.Column(name, column_type, nullable=True))
    for name, table, columns in _INDEXES:
        if name not in _indexes(table):
            op.create_index(name, table, list(columns))


def downgrade() -> None:
    """Drop the link columns and their indexes."""
    for name, table, _ in _INDEXES:
        if name in _indexes(table):
            op.drop_index(name, table_name=table)
    for table, names in (("tasks", _TASK_COLUMNS), ("managed_conversation_links", _LINK_COLUMNS)):
        existing = _columns(table)
        for name in reversed(names):
            if name in existing:
                op.drop_column(table, name)
