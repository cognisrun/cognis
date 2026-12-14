"""Portable, idempotent bootstrap shared with the packages migrations (214–219)."""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from cognis.store.models import Base

# Parents before children: the ledger and claims reference configurations.
PACKAGE_TABLES = (
    "package_versions",
    "package_configurations",
    "package_ledger",
    "package_claims",
    "package_plans",
)
# The caller a plan was computed for and the agent that applied it (migration 215).
PLAN_CALLER_COLUMNS = {"creation_origin": "VARCHAR(32)", "applied_by_agent_id": "VARCHAR"}
# The project a plan creates its configuration in (migration 217).
PLAN_PROJECT_COLUMN = "project_id"
# The documents the person picked in a published package's form fields (migration 219):
# (table, column).
PICK_COLUMNS = (("package_plans", "config_picks"), ("package_configurations", "picks"))


def ensure_packages(connection: Connection) -> None:
    """Create the package tables and their indexes when they are missing."""
    for name in PACKAGE_TABLES:
        Base.metadata.tables[name].create(connection, checkfirst=True)


def ensure_package_plan_callers(connection: Connection) -> None:
    """Add the plan caller columns; plans made before them stay null (a person's)."""
    columns = {column["name"] for column in inspect(connection).get_columns("package_plans")}
    for name, ddl in PLAN_CALLER_COLUMNS.items():
        if name not in columns:
            connection.execute(text(f"ALTER TABLE package_plans ADD COLUMN {name} {ddl}"))


def ensure_package_plan_project(connection: Connection) -> None:
    """Add the plan's project; plans made before it stay null (no project)."""
    columns = {column["name"] for column in inspect(connection).get_columns("package_plans")}
    if PLAN_PROJECT_COLUMN not in columns:
        connection.execute(
            text(f"ALTER TABLE package_plans ADD COLUMN {PLAN_PROJECT_COLUMN} VARCHAR")
        )


def ensure_package_picks(connection: Connection) -> None:
    """Add the recorded document picks; rows made before stay null (a pending plan then
    names no picked document, and a 0.24 setup's picks come from its pinned release)."""
    for table, column in PICK_COLUMNS:
        columns = {item["name"] for item in inspect(connection).get_columns(table)}
        if column not in columns:
            connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} JSON"))
