"""Remember what a stored harness transcript was produced with.

Thinking in a transcript is bound to the model, system prompt and tools it was produced
with. Rows from before this revision have no fingerprint and rebuild once.

Revision ID: 253_harness_transcript_binding
Revises: 252_harness_sessions
"""

from __future__ import annotations

from alembic import op

from cognis.store.harness_schema import ensure_transcript_binding

revision = "253_harness_transcript_binding"
down_revision = "252_harness_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the column; startup bootstrap may already have done so."""
    ensure_transcript_binding(op.get_bind())


def downgrade() -> None:
    """Drop the column."""
    with op.batch_alter_table("harness_sessions") as batch:
        batch.drop_column("config_fingerprint")
