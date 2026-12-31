"""Let a hook assignment opt out of running together with the agent's other idle hooks.

Revision ID: 256_hook_assignment_run_separately
Revises: 255_user_sso_identities
"""

from __future__ import annotations

from alembic import op

from cognis.store.hook_schema import ensure_hook_run_separately

revision = "256_hook_assignment_run_separately"
down_revision = "255_user_sso_identities"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Install the same idempotent column as startup bootstrap."""
    ensure_hook_run_separately(op.get_bind())


def downgrade() -> None:
    """Drop the opt-out column."""
    op.drop_column("agent_hook_assignments", "run_separately")
