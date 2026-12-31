"""Idempotent schema steps of ``harness_sessions`` shared by bootstrap and migrations."""

from __future__ import annotations

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

TABLE = "harness_sessions"
CONTINUATION_INDEX = "ix_harness_sessions_continuation"
_API_COLUMNS = ("api_token_id", "client_session", "history_fingerprint", "answer_fingerprint")


def ensure_transcript_binding(connection: Connection) -> None:
    """Add what a stored transcript was produced with (migration 253)."""

    columns = {column["name"] for column in inspect(connection).get_columns(TABLE)}
    if "config_fingerprint" not in columns:
        connection.execute(text(f"ALTER TABLE {TABLE} ADD COLUMN config_fingerprint VARCHAR"))


def ensure_api_sessions(connection: Connection) -> None:
    """Let a row belong to a ``/v1`` caller instead of a Cognis session (migration 254).

    Its session ID is then no Cognis session and it has no conversation. Needs the
    shape of migration 253.
    """

    inspector = inspect(connection)
    columns = {column["name"]: column for column in inspector.get_columns(TABLE)}
    session_keys = [
        key
        for key in inspector.get_foreign_keys(TABLE)
        if key["constrained_columns"] == ["session_id"]
    ]
    missing = [name for name in _API_COLUMNS if name not in columns]
    operations = Operations(MigrationContext.configure(connection))
    if session_keys or columns["conversation_id"]["nullable"] is False or missing:
        if connection.dialect.name == "sqlite":
            # SQLite names no foreign key and cannot drop one: copy the table without it.
            with operations.batch_alter_table(
                TABLE, recreate="always", copy_from=_table_253()
            ) as batch:
                batch.alter_column("conversation_id", existing_type=sa.String, nullable=True)
                for name in missing:
                    batch.add_column(sa.Column(name, sa.String, nullable=True))
        else:
            for key in session_keys:
                # PostgreSQL names every constraint.
                assert key["name"] is not None
                operations.drop_constraint(key["name"], TABLE, type_="foreignkey")
            operations.alter_column(TABLE, "conversation_id", nullable=True)
            for name in missing:
                operations.add_column(TABLE, sa.Column(name, sa.String, nullable=True))
    indexes = {index["name"] for index in inspect(connection).get_indexes(TABLE)}
    if CONTINUATION_INDEX not in indexes:
        operations.create_index(
            CONTINUATION_INDEX, TABLE, ["user_email", "provider_id", "history_fingerprint"]
        )


def _table_253() -> sa.Table:
    """The table after migration 253, without the foreign key of ``session_id``."""

    metadata = sa.MetaData()
    # Only the referenced keys, so the foreign keys resolve; these are never created.
    for table, key in (
        ("conversations", "conversation_id"),
        ("users", "email"),
        ("llm_providers", "provider_id"),
    ):
        sa.Table(table, metadata, sa.Column(key, sa.String, primary_key=True))
    return sa.Table(
        TABLE,
        metadata,
        sa.Column("harness_session_id", sa.String(36), primary_key=True),
        sa.Column("session_id", sa.String, nullable=False),
        sa.Column(
            "conversation_id",
            sa.String,
            sa.ForeignKey("conversations.conversation_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_email",
            sa.String,
            sa.ForeignKey("users.email", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "provider_id",
            sa.String,
            sa.ForeignKey("llm_providers.provider_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("harness", sa.String(32), nullable=False),
        sa.Column("model", sa.String, nullable=False),
        sa.Column("executor_id", sa.String, nullable=False),
        sa.Column("credential_fingerprint", sa.String, nullable=False),
        sa.Column("native_session_id", sa.String, nullable=True),
        sa.Column("native_version", sa.String, nullable=True),
        sa.Column("anchor", sa.String, nullable=True),
        sa.Column("config_fingerprint", sa.String, nullable=True),
        sa.Column("epoch", sa.BigInteger, nullable=False),
        sa.Column("parts", sa.JSON, nullable=False),
        sa.Column("revision", sa.BigInteger, nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.UniqueConstraint("session_id", name="uq_harness_sessions_session"),
        sa.Index("ix_harness_sessions_conversation", "conversation_id"),
        sa.Index("ix_harness_sessions_provider", "provider_id"),
    )
