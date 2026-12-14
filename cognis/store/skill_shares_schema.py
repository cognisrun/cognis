"""Portable, idempotent bootstrap shared with migration 216 (skill shares and store)."""

from __future__ import annotations

from typing import Any, cast

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from cognis.store.models import Base

SKILL_SHARES_TABLE = "skill_shares"
SKILL_PACKAGE_INDEX = "ix_skills_package_id"
# (table, column, DDL type) added in place by migration 216.
ADDED_COLUMNS = (
    ("skills", "package_id", "VARCHAR"),
    ("package_configurations", "dismissed_health_token", "VARCHAR(64)"),
)


def ensure_skill_shares_and_store(connection: Connection) -> None:
    """Add ``skills.package_id``, the dismissed health token and the ``skill_shares`` table."""

    inspector = cast(Any, inspect(connection))
    for table, column, ddl in ADDED_COLUMNS:
        if column not in {item["name"] for item in inspector.get_columns(table)}:
            connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
    (package_index,) = (
        index
        for index in Base.metadata.tables["skills"].indexes
        if index.name == SKILL_PACKAGE_INDEX
    )
    package_index.create(connection, checkfirst=True)
    Base.metadata.tables[SKILL_SHARES_TABLE].create(connection, checkfirst=True)
