"""Harness sessions of ``/v1`` callers.

Such a row has no Cognis session and no conversation. It belongs to the caller (user
and API token) and is found by fingerprints of the history it has seen.

Revision ID: 254_harness_api_sessions
Revises: 253_harness_transcript_binding
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from cognis.store.harness_schema import CONTINUATION_INDEX, ensure_api_sessions

revision = "254_harness_api_sessions"
down_revision = "253_harness_transcript_binding"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Change the table; startup bootstrap may already have done so."""
    ensure_api_sessions(op.get_bind())


def downgrade() -> None:
    """Drop the sessions of ``/v1`` callers, then restore the earlier shape.

    The reconciler removes their transcript objects, which no row names any more.
    """
    op.execute("DELETE FROM harness_sessions WHERE conversation_id IS NULL")
    op.drop_index(CONTINUATION_INDEX, table_name="harness_sessions")
    with op.batch_alter_table("harness_sessions") as batch:
        for name in ("answer_fingerprint", "history_fingerprint", "client_session", "api_token_id"):
            batch.drop_column(name)
        batch.alter_column("conversation_id", existing_type=sa.String, nullable=False)
        batch.create_foreign_key(
            "harness_sessions_session_id_fkey",
            "sessions",
            ["session_id"],
            ["session_id"],
            ondelete="CASCADE",
        )
