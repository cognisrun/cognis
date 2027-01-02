"""System notice columns and the Doctor report table, shared by bootstrap and Alembic.

The table is declared here, not taken from ``cognis.store.models``, so this revision
keeps creating the same schema when the model changes later.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.engine import Connection

_NOTICE_COLUMNS = {
    "severity": "VARCHAR",
    "dedupe_key": "VARCHAR",
    "subject": "JSON",
    "resolved_at": "TIMESTAMP",
    "occurrence": "INTEGER NOT NULL DEFAULT 1",
    "audience": "VARCHAR",
    "fix_admitted_occurrence": "INTEGER",
    "fix_turn_id": "VARCHAR",
    "fix_agent_id": "VARCHAR",
}

_METADATA = sa.MetaData()
# Only the referenced key, so the foreign key resolves; this revision never creates it.
sa.Table("users", _METADATA, sa.Column("email", sa.String(), primary_key=True))
_DOCTOR_REPORTS = sa.Table(
    "doctor_reports",
    _METADATA,
    sa.Column(
        "user_email",
        sa.String(),
        sa.ForeignKey("users.email", ondelete="CASCADE"),
        primary_key=True,
    ),
    sa.Column("generation", sa.Integer(), nullable=False, server_default="1"),
    sa.Column("run_id", sa.String(), nullable=False),
    sa.Column("status", sa.String(), nullable=False),
    sa.Column("checks", sa.JSON(), nullable=False),
    sa.Column("started_at", sa.TIMESTAMP(timezone=True), nullable=False),
    sa.Column("finished_at", sa.TIMESTAMP(timezone=True), nullable=True),
)


def ensure_system_notice_schema(connection: Connection) -> None:
    """Add the system notice columns and the per-person dedupe index; idempotent."""
    inspector = sa.inspect(connection)
    if "inbox_notifications" not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns("inbox_notifications")}
    postgresql = connection.dialect.name == "postgresql"
    for name, ddl in _NOTICE_COLUMNS.items():
        if name in existing:
            continue
        if postgresql and ddl == "TIMESTAMP":
            ddl = "TIMESTAMP WITH TIME ZONE"
        connection.execute(sa.text(f"ALTER TABLE inbox_notifications ADD COLUMN {name} {ddl}"))
    indexes = {index["name"] for index in inspector.get_indexes("inbox_notifications")}
    if "ux_inbox_user_dedupe" not in indexes:
        connection.execute(
            sa.text(
                "CREATE UNIQUE INDEX ux_inbox_user_dedupe "
                "ON inbox_notifications (user_email, dedupe_key)"
            )
        )
    _DOCTOR_REPORTS.create(connection, checkfirst=True)


def drop_system_notice_schema(connection: Connection) -> None:
    """Reverse :func:`ensure_system_notice_schema`; idempotent.

    Notices for a restricted audience are deleted first: code without the column
    would show them to every recipient, also to one who is no longer an admin.
    """
    inspector = sa.inspect(connection)
    if "doctor_reports" in inspector.get_table_names():
        connection.execute(sa.text("DROP TABLE doctor_reports"))
    if "inbox_notifications" not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns("inbox_notifications")}
    if "audience" in existing:
        connection.execute(sa.text("DELETE FROM inbox_notifications WHERE audience IS NOT NULL"))
    indexes = {index["name"] for index in inspector.get_indexes("inbox_notifications")}
    if "ux_inbox_user_dedupe" in indexes:
        connection.execute(sa.text("DROP INDEX ux_inbox_user_dedupe"))
    for name in _NOTICE_COLUMNS:
        if name in existing:
            connection.execute(sa.text(f"ALTER TABLE inbox_notifications DROP COLUMN {name}"))
