"""Model grade and discovery schema shared by startup bootstrap and Alembic.

The tables are defined here, not taken from the ORM, so the migration keeps the
shape it introduced when the ORM changes later.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.engine import Connection

SELECTION_TABLES = ("inference_routes", "model_routing")

_metadata = sa.MetaData()
_providers = sa.Table(
    "llm_providers", _metadata, sa.Column("provider_id", sa.String, primary_key=True)
)
_presence = sa.Table(
    "provider_model_presence",
    _metadata,
    sa.Column(
        "provider_id",
        sa.String,
        sa.ForeignKey("llm_providers.provider_id", ondelete="CASCADE"),
        primary_key=True,
    ),
    sa.Column("model_id", sa.String(512), primary_key=True),
    sa.Column("first_seen_at", sa.TIMESTAMP(timezone=True), nullable=False),
    sa.Column("last_seen_at", sa.TIMESTAMP(timezone=True), nullable=False),
    sa.Column("consecutive_misses", sa.Integer, nullable=False),
    sa.Column("missing_since", sa.TIMESTAMP(timezone=True)),
    sa.Column("saved_once", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("source", sa.String(16), nullable=False),
    sa.Column("entry", sa.JSON),
    sa.Column("provider_revision", sa.String(64)),
)
_state = sa.Table(
    "model_discovery_state",
    _metadata,
    sa.Column(
        "provider_id",
        sa.String,
        sa.ForeignKey("llm_providers.provider_id", ondelete="CASCADE"),
        primary_key=True,
    ),
    sa.Column("checked_at", sa.TIMESTAMP(timezone=True)),
    sa.Column("next_check_at", sa.TIMESTAMP(timezone=True), nullable=False),
    sa.Column("catalog_digest", sa.String(64)),
    sa.Column("failures", sa.Integer, nullable=False),
    sa.Column("error", sa.String(200)),
    sa.Column("claim_token", sa.String(32)),
    sa.Column("claim_until", sa.TIMESTAMP(timezone=True)),
)
_offers = sa.Table(
    "model_offers",
    _metadata,
    sa.Column("offer_id", sa.String, primary_key=True),
    sa.Column("owner_email", sa.String, nullable=False),
    sa.Column("kind", sa.String(16), nullable=False),
    sa.Column("subject_type", sa.String(32), nullable=False),
    sa.Column("subject_ref", sa.String(512), nullable=False),
    sa.Column("subject_label", sa.String(200), nullable=False),
    sa.Column("from_model", sa.String(512), nullable=False),
    sa.Column("to_model", sa.String(512)),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("dedupe_key", sa.String(64), nullable=False),
    sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
    sa.Column("resolved_at", sa.TIMESTAMP(timezone=True)),
    sa.Column("subject_revision", sa.String(64)),
    sa.UniqueConstraint("dedupe_key", name="uq_model_offers_dedupe"),
    sa.Index("ix_model_offers_owner_status", "owner_email", "status"),
)
NEW_TABLES = (_presence, _state, _offers)


def ensure_model_grades_schema(connection: Connection) -> None:
    """Add the selection columns and create the discovery and offer tables."""
    inspector = sa.inspect(connection)
    for name in SELECTION_TABLES:
        if "selection" not in {column["name"] for column in inspector.get_columns(name)}:
            connection.execute(sa.text(f"ALTER TABLE {name} ADD COLUMN selection JSON"))
    for table in NEW_TABLES:
        table.create(connection, checkfirst=True)


def drop_model_grades_schema(connection: Connection) -> None:
    """Remove what ``ensure_model_grades_schema`` added."""
    for table in reversed(NEW_TABLES):
        table.drop(connection, checkfirst=True)
    for name in SELECTION_TABLES:
        connection.execute(sa.text(f"ALTER TABLE {name} DROP COLUMN selection"))
