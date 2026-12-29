"""Board work records its start authorization and waits for a per-agent slot.

Usage attempts get task and conversation indexes so a work item's cost is a
bounded read (docs/specs/work-board-v2.md §9).

Revision ID: 234_work_start_queue
Revises: 233_remove_orphaned_credential_grants
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.schema import CreateIndex

import cognis.store.usage.models  # noqa: F401 - registers the usage tables
from cognis.store.models import Base

revision = "234_work_start_queue"
down_revision = "233_remove_orphaned_credential_grants"
branch_labels = None
depends_on = None

_TASK_COLUMNS = (
    ("work_authorization", sa.JSON()),
    ("work_slot", sa.String(64)),
    ("work_slot_limit", sa.Integer()),
)
_USAGE_INDEXES = ("ix_usage_attempt_task", "ix_usage_attempt_conversation")


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {str(index["name"]) for index in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    """Add nullable columns; existing tasks have no authorization and no slot."""
    existing = _columns("tasks")
    for name, column_type in _TASK_COLUMNS:
        if name not in existing:
            op.add_column("tasks", sa.Column(name, column_type, nullable=True))
    if "ix_tasks_work_slot" not in _indexes("tasks"):
        op.create_index("ix_tasks_work_slot", "tasks", ["work_slot", "status"])
    for index in Base.metadata.tables["usage_attempts"].indexes:
        if index.name in _USAGE_INDEXES:
            # Bootstrap may already have installed it.
            op.get_bind().execute(CreateIndex(index, if_not_exists=True))


def downgrade() -> None:
    """Drop the columns and the accelerators; usage facts stay."""
    for name in _USAGE_INDEXES:
        if name in _indexes("usage_attempts"):
            op.drop_index(name, table_name="usage_attempts")
    if "ix_tasks_work_slot" in _indexes("tasks"):
        op.drop_index("ix_tasks_work_slot", table_name="tasks")
    existing = _columns("tasks")
    for name, _ in reversed(_TASK_COLUMNS):
        if name in existing:
            op.drop_column("tasks", name)
