"""Let managed app channels lead to people on other instances (docs/specs/08-federation.md §9).

Revision ID: 242_federated_channels
Revises: 241_federation_directory
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from cognis.store.federation_schema import ensure_federation_channels

revision = "242_federated_channels"
down_revision = "241_federation_directory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the columns; startup bootstrap may already have done so."""
    ensure_federation_channels(op.get_bind())


def downgrade() -> None:
    """End the channels to remote people, which the older release cannot serve."""
    connection = op.get_bind()
    for statement in (
        "DELETE FROM app_channel_deliveries WHERE recipient_email IS NULL",
        "UPDATE managed_conversation_links SET conversation_state = 'cancelled', "
        "turn_state = 'cancelled', active_turn_id = NULL WHERE conversation_state = 'open' AND "
        "link_id IN (SELECT link_id FROM managed_channel_bindings "
        "WHERE channel_type = 'federated')",
        "UPDATE managed_channel_bindings SET state = 'cancelled', active_route_key = NULL "
        "WHERE channel_type = 'federated' AND active_route_key IS NOT NULL",
        "UPDATE channel_delivery_outbox SET status = 'suppressed' WHERE channel_type = 'federated' "
        "AND status IN ('pending', 'sending', 'failed', 'uncertain')",
        "DELETE FROM channel_observed_targets WHERE channel_type = 'federated'",
        "DELETE FROM federation_outbox WHERE resource_type IN ('channel', 'channel_decline')",
    ):
        connection.execute(sa.text(statement))
    op.drop_index("ix_app_channel_delivery_principal", table_name="app_channel_deliveries")
    with op.batch_alter_table("app_channel_deliveries") as batch:
        batch.drop_constraint("ck_app_channel_deliveries_one_recipient", type_="check")
        batch.drop_constraint("fk_app_channel_deliveries_principal", type_="foreignkey")
        batch.drop_column("recipient_principal_id")
        batch.alter_column("recipient_email", existing_type=sa.String(), nullable=False)
    for column in ("federation_ended_at", "federation_notified_version", "federation_version"):
        op.drop_column("managed_channel_bindings", column)
