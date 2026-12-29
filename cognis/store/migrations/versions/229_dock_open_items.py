"""Add the dashboard dock's open items, shared by a person's devices.

Revision ID: 229_dock_open_items
Revises: 228_managed_link_origin
"""

import sqlalchemy as sa
from alembic import op

revision = "229_dock_open_items"
down_revision = "228_managed_link_origin"
branch_labels = None
depends_on = None


def _user_email() -> sa.Column[str]:
    return sa.Column(
        "user_email",
        sa.String(),
        sa.ForeignKey("users.email", ondelete="CASCADE"),
        primary_key=True,
    )


def upgrade() -> None:
    """Match the idempotent new-table startup path in Base.metadata.create_all."""
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("dock_open_items"):
        op.create_table(
            "dock_open_items",
            _user_email(),
            sa.Column("scope", sa.String(), primary_key=True),
            sa.Column("kind", sa.String(32), primary_key=True),
            sa.Column("item_id", sa.String(500), primary_key=True),
            sa.Column("opened_at", sa.TIMESTAMP(timezone=True), nullable=False),
            sa.Column("last_active_at", sa.TIMESTAMP(timezone=True), nullable=False),
        )
        op.create_index(
            "ix_dock_open_items_scope_recency",
            "dock_open_items",
            ["user_email", "scope", "last_active_at"],
        )
    if not inspector.has_table("dock_open_item_scopes"):
        op.create_table(
            "dock_open_item_scopes",
            _user_email(),
            sa.Column("scope", sa.String(), primary_key=True),
            sa.Column("revision", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        )


def downgrade() -> None:
    """Remove only this revision's tables."""
    inspector = sa.inspect(op.get_bind())
    for table in ("dock_open_item_scopes", "dock_open_items"):
        if inspector.has_table(table):
            op.drop_table(table)
