"""Accounts at identity providers that users sign in with (single sign-on).

Revision ID: 255_user_sso_identities
Revises: 254_harness_api_sessions
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "255_user_sso_identities"
down_revision = "254_harness_api_sessions"
branch_labels = None
depends_on = None

_TABLE = "user_sso_identities"


def upgrade() -> None:
    """Create the table unless a startup bootstrap already did."""
    if sa.inspect(op.get_bind()).has_table(_TABLE):
        return
    op.create_table(
        _TABLE,
        sa.Column("identity_id", sa.String(), nullable=False),
        sa.Column("provider_id", sa.String(length=32), nullable=False),
        sa.Column("issuer", sa.String(), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("user_email", sa.String(), nullable=False),
        sa.Column("provider_email", sa.String(length=320), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("last_login_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_email"], ["users.email"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("identity_id"),
        sa.UniqueConstraint("issuer", "subject", name="uq_user_sso_identities_issuer_subject"),
        sa.UniqueConstraint(
            "user_email", "provider_id", name="uq_user_sso_identities_user_provider"
        ),
    )
    op.create_index("ix_user_sso_identities_user_email", _TABLE, ["user_email"])


def downgrade() -> None:
    """Drop the links; accounts without a password can no longer sign in."""
    if not sa.inspect(op.get_bind()).has_table(_TABLE):
        return
    op.drop_index("ix_user_sso_identities_user_email", table_name=_TABLE)
    op.drop_table(_TABLE)
