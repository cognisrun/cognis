"""System notices on the inbox (severity, dedupe, resolution) and the Doctor report table.

Revision ID: 257_system_notices_and_doctor
Revises: 256_hook_assignment_run_separately
"""

from __future__ import annotations

from alembic import op

from cognis.store.setup_schema import drop_system_notice_schema, ensure_system_notice_schema

revision = "257_system_notices_and_doctor"
down_revision = "256_hook_assignment_run_separately"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Install the same idempotent schema as startup bootstrap."""
    ensure_system_notice_schema(op.get_bind())


def downgrade() -> None:
    """Drop the notice columns, their index and the Doctor reports."""
    drop_system_notice_schema(op.get_bind())
