"""Add the user's connections to Bitwarden-compatible vaults.

Revision ID: 231_credential_store_connections
Revises: 230_credential_external_source
"""

import sqlalchemy as sa
from alembic import op

revision = "231_credential_store_connections"
down_revision = "230_credential_external_source"
branch_labels = None
depends_on = None

TABLE = "credential_store_connections"


def upgrade() -> None:
    bind = op.get_bind()
    # Startup bootstrap of a database still stamped earlier may have created it already.
    if TABLE in sa.inspect(bind).get_table_names():
        return
    op.create_table(
        TABLE,
        sa.Column("connection_id", sa.String(), primary_key=True),
        sa.Column("user_email", sa.String(), sa.ForeignKey("users.email"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("server", sa.String(), nullable=False),
        sa.Column("base_url", sa.String(), nullable=True),
        sa.Column("credential_id", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("last_ok_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(), nullable=True),
        sa.Column("last_error_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_email", "credential_id"],
            ["credentials.user_email", "credentials.credential_id"],
            name="fk_credential_store_connections_credential",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("user_email", "name", name="uq_credential_store_connections_name"),
        sa.CheckConstraint(
            "provider IN ('bitwarden')", name="ck_credential_store_connections_provider"
        ),
        sa.CheckConstraint(
            "server IN ('bitwarden_us', 'bitwarden_eu', 'custom')",
            name="ck_credential_store_connections_server",
        ),
        sa.CheckConstraint(
            "(server = 'custom') = (base_url IS NOT NULL)",
            name="ck_credential_store_connections_base_url",
        ),
    )
    op.create_index(
        "ix_credential_store_connections_credential",
        TABLE,
        ["user_email", "credential_id"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    count = bind.execute(sa.text(f"SELECT COUNT(*) FROM {TABLE}")).scalar_one()
    if count:
        raise RuntimeError(
            f"Cannot downgrade: {count} credential store connection(s) exist. "
            "Delete the connections first."
        )
    op.drop_index("ix_credential_store_connections_credential", table_name=TABLE)
    op.drop_table(TABLE)
