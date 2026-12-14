"""Portable, idempotent bootstrap shared with migration 218 (package publishing)."""

from __future__ import annotations

from typing import Any, cast

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from cognis.store.models import Base

# Parents of nothing: these reference packages by ID only.
PUBLISHING_TABLES = (
    "package_publishers",
    "package_release_skills",
    "package_audiences",
    "package_fences",
)
# (table, column, DDL type) added in place by migration 218. Existing (bundled)
# versions get the server defaults: visible to everyone, not executable.
ADDED_COLUMNS = (
    ("package_versions", "release_digest", "VARCHAR(64)"),
    ("package_versions", "storage_ref", "VARCHAR(255)"),
    ("package_versions", "published_by", "VARCHAR"),
    ("package_versions", "visibility", "VARCHAR(16) NOT NULL DEFAULT 'everyone'"),
    ("package_versions", "visibility_targets", "JSON"),
    ("package_versions", "size_bytes", "BIGINT"),
    ("package_versions", "released_at", "TIMESTAMP WITH TIME ZONE"),
    ("package_versions", "withdrawn_at", "TIMESTAMP WITH TIME ZONE"),
    ("package_versions", "capabilities", "JSON"),
    ("package_versions", "executable", "BOOLEAN NOT NULL DEFAULT false"),
    ("package_plans", "release_digest", "VARCHAR(64)"),
    ("package_plans", "audience_id", "VARCHAR(64)"),
    ("package_plans", "audience_version", "VARCHAR(64)"),
)


def ensure_package_publishing(connection: Connection) -> None:
    """Add the release columns, the plan's release binding and the publishing tables."""

    inspector = cast(Any, inspect(connection))
    for table, column, ddl in ADDED_COLUMNS:
        if column not in {item["name"] for item in inspector.get_columns(table)}:
            connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
    for name in PUBLISHING_TABLES:
        Base.metadata.tables[name].create(connection, checkfirst=True)
