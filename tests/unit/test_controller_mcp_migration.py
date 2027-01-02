"""Migration 260 and its bootstrap: MCP servers made before stay on their executors."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import inspect, text

from cognis.store.controller_mcp_schema import CATALOG_TABLE, ensure_controller_mcp
from tests.unit.test_packages_migration import _engines, _run

MIGRATION = ("cognis.store.migrations.versions.260_controller_mcp",)


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
@pytest.mark.parametrize("upgrade_path", ["bootstrap", "alembic"])
async def test_servers_made_before_stay_on_executors(tmp_path, backend, upgrade_path):
    schema = f"mcp_{uuid.uuid4().hex}"
    admin, engine = await _engines(tmp_path, backend, schema)

    def servers(conn) -> list[tuple]:
        return list(conn.execute(text("SELECT server_id, name FROM mcp_servers")))

    def exercise(conn):
        # The columns of mcp_servers that matter here, as 259 had them.
        conn.execute(
            text(
                "CREATE TABLE mcp_servers (server_id VARCHAR PRIMARY KEY, "
                "name VARCHAR NOT NULL, owner_email VARCHAR NOT NULL)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO mcp_servers (server_id, name, owner_email) "
                "VALUES ('mcp_1', 'tasks', 'alice@example.org')"
            )
        )
        for _ in range(2):
            if upgrade_path == "bootstrap":
                ensure_controller_mcp(conn)
            else:
                _run(conn, "upgrade", MIGRATION)
        assert list(conn.execute(text("SELECT server_id, host FROM mcp_servers"))) == [
            ("mcp_1", "executor")
        ]
        inspector = inspect(conn)
        assert {
            column["name"]: column["nullable"] for column in inspector.get_columns(CATALOG_TABLE)
        } == {"server_id": False, "tools": False, "listed_at": False, "error_code": True}
        (foreign_key,) = inspector.get_foreign_keys(CATALOG_TABLE)
        assert foreign_key["referred_table"] == "mcp_servers"
        assert foreign_key["options"].get("ondelete") == "CASCADE"
        if upgrade_path == "bootstrap":
            return
        _run(conn, "downgrade", MIGRATION)
        assert "host" not in {column["name"] for column in inspect(conn).get_columns("mcp_servers")}
        assert CATALOG_TABLE not in inspect(conn).get_table_names()
        assert servers(conn) == [("mcp_1", "tasks")]

    try:
        async with engine.begin() as conn:
            await conn.run_sync(exercise)
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_migrations_and_bootstrap_build_the_same_schema(tmp_path, backend):
    """259 and 260 by Alembic and by bootstrap leave identical tables, keys and indexes."""
    from cognis.store.packages_schema import (
        CHECKS_TABLE,
        ensure_package_checks,
        ensure_package_plan_callers,
        ensure_packages,
    )

    migrations = (
        "cognis.store.migrations.versions.259_package_checks",
        "cognis.store.migrations.versions.260_controller_mcp",
    )

    def build(upgrade_path: str):
        def run(conn) -> dict[str, object]:
            ensure_packages(conn)
            ensure_package_plan_callers(conn)
            conn.execute(
                text(
                    "CREATE TABLE mcp_servers (server_id VARCHAR PRIMARY KEY, "
                    "name VARCHAR NOT NULL, owner_email VARCHAR NOT NULL)"
                )
            )
            if upgrade_path == "bootstrap":
                ensure_package_checks(conn)
                ensure_controller_mcp(conn)
            else:
                _run(conn, "upgrade", migrations)
            inspector = inspect(conn)
            shape: dict[str, object] = {}
            for table in (CHECKS_TABLE, CATALOG_TABLE, "mcp_servers"):
                shape[table] = {
                    "columns": [
                        (c["name"], str(c["type"]), c["nullable"], str(c.get("default")))
                        for c in inspector.get_columns(table)
                    ],
                    "primary_key": inspector.get_pk_constraint(table)["constrained_columns"],
                    "foreign_keys": sorted(
                        (
                            tuple(fk["constrained_columns"]),
                            fk["referred_table"],
                            fk["options"].get("ondelete"),
                        )
                        for fk in inspector.get_foreign_keys(table)
                    ),
                    "indexes": sorted(
                        (tuple(index["column_names"]), bool(index["unique"]))
                        for index in inspector.get_indexes(table)
                    ),
                }
            return shape

        return run

    shapes = []
    for upgrade_path in ("alembic", "bootstrap"):
        schema = f"parity_{uuid.uuid4().hex}"
        (tmp_path / upgrade_path).mkdir()
        admin, engine = await _engines(tmp_path / upgrade_path, backend, schema)
        try:
            async with engine.begin() as conn:
                shapes.append(await conn.run_sync(build(upgrade_path)))
        finally:
            await engine.dispose()
            if admin is not None:
                async with admin.begin() as conn:
                    await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
                await admin.dispose()
    assert shapes[0] == shapes[1]
