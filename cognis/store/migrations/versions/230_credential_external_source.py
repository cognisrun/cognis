"""Let a credential row point at a value held in an external source.

Revision ID: 230_credential_external_source
Revises: 229_dock_open_items
"""

import sqlalchemy as sa
from alembic import op

revision = "230_credential_external_source"
down_revision = "229_dock_open_items"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Startup bootstrap of a database still stamped earlier may have added them already.
    columns = {item["name"] for item in sa.inspect(op.get_bind()).get_columns("credentials")}
    if "source" not in columns:
        op.add_column(
            "credentials",
            sa.Column("source", sa.String(), nullable=False, server_default=sa.text("'builtin'")),
        )
    if "external_ref" not in columns:
        op.add_column("credentials", sa.Column("external_ref", sa.JSON(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # Held until the migration transaction ends, so no link can be created between the
        # count and the DROP COLUMN (which escalates to ACCESS EXCLUSIVE in this transaction).
        bind.execute(sa.text("LOCK TABLE credentials IN SHARE ROW EXCLUSIVE MODE"))
    linked = bind.execute(
        sa.text("SELECT COUNT(*) FROM credentials WHERE source <> 'builtin'")
    ).scalar_one()
    if linked:
        raise RuntimeError(
            f"Cannot downgrade: {linked} linked credential(s) exist and their links would be "
            "lost. Delete the linked credentials first."
        )
    op.drop_column("credentials", "external_ref")
    op.drop_column("credentials", "source")
