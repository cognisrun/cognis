"""Portable, idempotent bootstrap shared with migration 258 (controller-hosted MCP servers)."""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from cognis.store.models import Base

HOST_COLUMN = ("mcp_servers", "host")
CATALOG_TABLE = "mcp_controller_catalogs"


def ensure_controller_mcp(connection: Connection) -> None:
    """Add the server host and the catalog table; servers made before stay on executors."""
    table, column = HOST_COLUMN
    if column not in {item["name"] for item in inspect(connection).get_columns(table)}:
        connection.execute(
            text(f"ALTER TABLE {table} ADD COLUMN {column} VARCHAR NOT NULL DEFAULT 'executor'")
        )
    Base.metadata.tables[CATALOG_TABLE].create(connection, checkfirst=True)
