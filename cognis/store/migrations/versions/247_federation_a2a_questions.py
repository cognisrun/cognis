"""Let an agent ask a person on another instance (docs/specs/08-federation.md §11.3).

Tasks from before this can take no questions, so there is nothing to fill in.

Revision ID: 247_federation_a2a_questions
Revises: 246_federation_item_choices
"""

from __future__ import annotations

from alembic import op

from cognis.store.federation_schema import (
    FEDERATION_A2A_QUESTION_COLUMNS,
    ensure_federation_a2a_questions,
)

revision = "247_federation_a2a_questions"
down_revision = "246_federation_item_choices"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the columns; startup bootstrap may already have done so."""
    ensure_federation_a2a_questions(op.get_bind())


def downgrade() -> None:
    """Drop them. An open question ends as one that nobody answers."""
    for table, name, _ in reversed(FEDERATION_A2A_QUESTION_COLUMNS):
        op.drop_column(table, name)
