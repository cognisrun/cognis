"""Connect with agents and programs outside Cognis (docs/specs/08-federation.md §11.5, 11.6).

Revision ID: 249_external_agents
Revises: 248_federation_projects
"""

from __future__ import annotations

from alembic import op

from cognis.store.federation_schema import (
    EXTERNAL_AGENT_COLUMNS,
    EXTERNAL_AGENT_TABLES,
    ensure_external_agents,
    take_it_back,
)

revision = "249_external_agents"
down_revision = "248_federation_projects"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the tables and references; startup bootstrap may already have done so."""
    ensure_external_agents(op.get_bind())


def downgrade() -> None:
    """Drop them, with what refers to them. The conversations stay readable for their owners."""
    take_it_back(
        op.get_bind(),
        table="a2a_tasks",
        column="principal_id",
        other="access_key_id",
        check="ck_a2a_tasks_one_caller",
    )
    take_it_back(
        op.get_bind(),
        table="a2a_remote_tasks",
        column="item_id",
        other="external_agent_id",
        check="ck_a2a_remote_tasks_one_agent",
    )
    for table, name in reversed(EXTERNAL_AGENT_COLUMNS):
        op.drop_column(table, name)
    for name in reversed(EXTERNAL_AGENT_TABLES):
        op.drop_table(name)
