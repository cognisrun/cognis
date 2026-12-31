"""Add the sign-in with the home instance (docs/specs/08-federation.md §16.2).

No account has a home identity until its owner links one, so there is nothing to fill in.

Revision ID: 244_federation_home_login
Revises: 243_federation_a2a_client
"""

from __future__ import annotations

from alembic import op

from cognis.store.federation_schema import (
    FEDERATION_HOME_LOGIN_COLUMNS,
    FEDERATION_HOME_LOGIN_TABLES,
    ensure_federation_home_login,
)

revision = "244_federation_home_login"
down_revision = "243_federation_a2a_client"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the tables and the column; startup bootstrap may already have done so."""
    ensure_federation_home_login(op.get_bind())


def downgrade() -> None:
    """Drop them. A later upgrade starts without home identities, which have to be linked again.

    Half-finished sign-ins end first: the older release would ask only for the second factor,
    whatever happened to the instance that vouched for the person.
    """
    op.execute("DELETE FROM mfa_challenges WHERE home_origin IS NOT NULL")
    for name in reversed(FEDERATION_HOME_LOGIN_TABLES):
        op.drop_table(name)
    for table, name, _ in reversed(FEDERATION_HOME_LOGIN_COLUMNS):
        op.drop_column(table, name)
