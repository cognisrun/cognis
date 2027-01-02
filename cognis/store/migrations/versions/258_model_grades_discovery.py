"""Model grades: route and role selection, discovery ledger and model offers.

Revision ID: 258_model_grades_discovery
Revises: 257_system_notices_and_doctor
"""

from __future__ import annotations

from alembic import op

from cognis.store.model_grades_schema import drop_model_grades_schema, ensure_model_grades_schema

revision = "258_model_grades_discovery"
down_revision = "257_system_notices_and_doctor"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Install the same idempotent schema as startup bootstrap."""
    ensure_model_grades_schema(op.get_bind())


def downgrade() -> None:
    """Drop the tables and selection columns."""
    drop_model_grades_schema(op.get_bind())
