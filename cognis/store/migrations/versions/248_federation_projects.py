"""Add what projects shared between instances need (docs/specs/08-federation.md §12).

No agent of somebody other than the project's owner is offered to people on other instances
until its own owner agrees.

Revision ID: 248_federation_projects
Revises: 247_federation_a2a_questions
"""

from __future__ import annotations

from alembic import op

from cognis.store.federation_schema import (
    FEDERATION_PROJECT_COLUMNS,
    FEDERATION_PROJECT_TABLES,
    ensure_federation_projects,
)

revision = "248_federation_projects"
down_revision = "247_federation_a2a_questions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the table and the columns; startup bootstrap may already have done so."""
    ensure_federation_projects(op.get_bind())


def downgrade() -> None:
    """Drop them. A later upgrade starts with everything unread, and asks agent owners again."""
    for name in reversed(FEDERATION_PROJECT_TABLES):
        op.drop_table(name)
    for table, name, _ in reversed(FEDERATION_PROJECT_COLUMNS):
        op.drop_column(table, name)
