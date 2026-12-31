"""Give every person a username and a profile (docs/specs/08-federation.md §4).

Production validates the schema without running bootstrap, so the username
backfill runs here in full.

Revision ID: 235_user_profiles
Revises: 234_work_start_queue
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from cognis.store.user_profiles_schema import (
    USER_PROFILE_COLUMNS,
    USERNAME_INDEX,
    ensure_user_profiles,
)

revision = "235_user_profiles"
down_revision = "234_work_start_queue"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the columns, backfill usernames and enforce their uniqueness."""
    ensure_user_profiles(op.get_bind())


def downgrade() -> None:
    """Drop the profile columns; a later upgrade generates usernames again."""
    inspector = sa.inspect(op.get_bind())
    if USERNAME_INDEX in {index["name"] for index in inspector.get_indexes("users")}:
        op.drop_index(USERNAME_INDEX, table_name="users")
    existing = {column["name"] for column in inspector.get_columns("users")}
    for name in reversed(USER_PROFILE_COLUMNS):
        if name in existing:
            op.drop_column("users", name)
