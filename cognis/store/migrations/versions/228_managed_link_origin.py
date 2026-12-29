"""Managed conversation links started from a document or app record their origin.

Existing links keep NULL origin columns and stay controlled from their chat.

Revision ID: 228_managed_link_origin
Revises: 227_rich_work_starts
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "228_managed_link_origin"
down_revision = "227_rich_work_starts"
branch_labels = None
depends_on = None

_TABLE = "managed_conversation_links"
_COLUMNS = ("origin_type", "origin_id", "origin_anchor")
_INDEX = "ix_managed_conversation_links_owner_origin"


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def _indexes() -> set[str]:
    return {str(index["name"]) for index in sa.inspect(op.get_bind()).get_indexes(_TABLE)}


def upgrade() -> None:
    """Add the nullable origin columns and the owner/origin index."""
    existing = _columns()
    for name in _COLUMNS:
        if name not in existing:
            op.add_column(_TABLE, sa.Column(name, sa.String(), nullable=True))
    if _INDEX not in _indexes():
        op.create_index(_INDEX, _TABLE, ["user_email", "origin_type", "origin_id"])


def downgrade() -> None:
    """Drop the origin index and columns."""
    if _INDEX in _indexes():
        op.drop_index(_INDEX, table_name=_TABLE)
    existing = _columns()
    for name in reversed(_COLUMNS):
        if name in existing:
            op.drop_column(_TABLE, name)
