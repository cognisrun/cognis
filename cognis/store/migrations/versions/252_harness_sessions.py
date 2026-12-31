"""Metadata of harness sessions.

The native transcripts they describe are a rebuildable cache in artifact storage.

Revision ID: 252_harness_sessions
Revises: 251_command_descriptions
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "252_harness_sessions"
down_revision = "251_command_descriptions"
branch_labels = None
depends_on = None


def _table() -> sa.Table:
    """The table as this revision creates it; later revisions change it."""
    metadata = sa.MetaData()
    # Only the referenced keys, so the foreign keys resolve; these are never created.
    for table, key in (
        ("sessions", "session_id"),
        ("conversations", "conversation_id"),
        ("users", "email"),
        ("llm_providers", "provider_id"),
    ):
        sa.Table(table, metadata, sa.Column(key, sa.String, primary_key=True))
    return sa.Table(
        "harness_sessions",
        metadata,
        sa.Column("harness_session_id", sa.String(36), primary_key=True),
        sa.Column(
            "session_id",
            sa.String,
            sa.ForeignKey("sessions.session_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            sa.String,
            sa.ForeignKey("conversations.conversation_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_email",
            sa.String,
            sa.ForeignKey("users.email", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "provider_id",
            sa.String,
            sa.ForeignKey("llm_providers.provider_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("harness", sa.String(32), nullable=False),
        sa.Column("model", sa.String, nullable=False),
        sa.Column("executor_id", sa.String, nullable=False),
        sa.Column("credential_fingerprint", sa.String, nullable=False),
        sa.Column("native_session_id", sa.String, nullable=True),
        sa.Column("native_version", sa.String, nullable=True),
        sa.Column("anchor", sa.String, nullable=True),
        sa.Column("epoch", sa.BigInteger, nullable=False),
        sa.Column("parts", sa.JSON, nullable=False),
        sa.Column("revision", sa.BigInteger, nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.UniqueConstraint("session_id", name="uq_harness_sessions_session"),
        sa.Index("ix_harness_sessions_conversation", "conversation_id"),
        sa.Index("ix_harness_sessions_provider", "provider_id"),
    )


def upgrade() -> None:
    """Create the table unless a startup bootstrap already did."""
    _table().create(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    """Drop the table; losing it costs a rebuild from the session history."""
    _table().drop(bind=op.get_bind(), checkfirst=True)
