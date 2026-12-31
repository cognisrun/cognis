"""Migrations 252 to 254 and their startup bootstrap twin: the harness sessions table."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine

from cognis.bootstrap import run_schema_bootstrap
from cognis.store.database import create_engine

PREVIOUS = "251_command_descriptions"
CREATED = "252_harness_sessions"
BINDING = "253_harness_transcript_binding"
API = "254_harness_api_sessions"
TABLE = "harness_sessions"


async def _alembic(engine: AsyncEngine, action: str, revision: str) -> None:
    config = Config("cognis/store/migrations/alembic.ini")
    config.set_main_option(
        "sqlalchemy.url", engine.url.render_as_string(hide_password=False).replace("%", "%%")
    )
    config.config_file_name = None

    def run(connection: sa.Connection) -> None:
        config.attributes["connection"] = connection
        getattr(command, action)(config, revision)
        connection.commit()

    async with engine.connect() as connection:
        await connection.run_sync(run)


async def _shape(engine: AsyncEngine) -> dict[str, Any]:
    def inspect(connection: sa.Connection) -> dict[str, Any]:
        inspector = sa.inspect(connection)
        if TABLE not in inspector.get_table_names():
            return {}
        return {
            "columns": {
                column["name"]: (column["nullable"], str(column["type"]).upper())
                for column in inspector.get_columns(TABLE)
            },
            "primary_key": inspector.get_pk_constraint(TABLE)["constrained_columns"],
            "foreign_keys": sorted(
                (item["constrained_columns"], item["referred_table"], item["options"]["ondelete"])
                for item in inspector.get_foreign_keys(TABLE)
            ),
            "unique": [item["column_names"] for item in inspector.get_unique_constraints(TABLE)],
            "indexes": sorted(
                str(item["column_names"])
                for item in inspector.get_indexes(TABLE)
                if not item["unique"]
            ),
        }

    async with engine.connect() as connection:
        return await connection.run_sync(inspect)


async def _users(engine: AsyncEngine) -> list[str]:
    async with engine.connect() as connection:
        found = await connection.scalars(sa.text("SELECT email FROM users ORDER BY email"))
        return [email for email in found if email.endswith("@example.com")]


async def _exercise(engine: AsyncEngine) -> None:
    await _alembic(engine, "upgrade", PREVIOUS)
    assert await _shape(engine) == {}
    async with engine.begin() as connection:
        await connection.execute(
            sa.text(
                "INSERT INTO users (email, role, is_active, created_at, updated_at, auth_version)"
                " VALUES ('alice@example.com', 'user', true, CURRENT_TIMESTAMP,"
                " CURRENT_TIMESTAMP, 0)"
            )
        )

    await _alembic(engine, "upgrade", CREATED)
    migrated = await _shape(engine)
    assert set(migrated["columns"]) == {
        "harness_session_id",
        "session_id",
        "conversation_id",
        "user_email",
        "provider_id",
        "harness",
        "model",
        "executor_id",
        "credential_fingerprint",
        "native_session_id",
        "native_version",
        "anchor",
        "epoch",
        "parts",
        "revision",
        "created_at",
        "updated_at",
    }
    assert {name for name, (nullable, _type) in migrated["columns"].items() if nullable} == {
        "native_session_id",
        "native_version",
        "anchor",
    }
    assert migrated["primary_key"] == ["harness_session_id"]
    assert migrated["unique"] == [["session_id"]]
    assert migrated["indexes"] == ["['conversation_id']", "['provider_id']"]
    assert migrated["foreign_keys"] == [
        (["conversation_id"], "conversations", "CASCADE"),
        (["provider_id"], "llm_providers", "CASCADE"),
        (["session_id"], "sessions", "CASCADE"),
        (["user_email"], "users", "CASCADE"),
    ]

    await _alembic(engine, "upgrade", BINDING)
    bound = await _shape(engine)
    assert bound == {
        **migrated,
        "columns": {**migrated["columns"], "config_fingerprint": (True, "VARCHAR")},
    }
    await _alembic(engine, "upgrade", API)
    api = await _shape(engine)
    columns = dict(bound["columns"])
    columns["conversation_id"] = (True, columns["conversation_id"][1])
    for name in ("api_token_id", "client_session", "history_fingerprint", "answer_fingerprint"):
        columns[name] = (True, "VARCHAR")
    assert api == {
        **bound,
        "columns": columns,
        # A row of a /v1 caller has no Cognis session.
        "foreign_keys": [key for key in bound["foreign_keys"] if key[0] != ["session_id"]],
        "indexes": sorted(
            [*bound["indexes"], "['user_email', 'provider_id', 'history_fingerprint']"]
        ),
    }
    await _alembic(engine, "downgrade", BINDING)
    assert await _shape(engine) == bound
    await _alembic(engine, "downgrade", CREATED)
    assert await _shape(engine) == migrated

    await _alembic(engine, "downgrade", PREVIOUS)
    assert await _shape(engine) == {}

    # Bootstrap on the previous schema creates the same table; twice changes nothing.
    await run_schema_bootstrap(engine)
    await run_schema_bootstrap(engine)
    assert await _shape(engine) == api
    # The migrations tolerate the table that a startup bootstrap created.
    await _alembic(engine, "upgrade", API)
    assert await _shape(engine) == api
    assert await _users(engine) == ["alice@example.com"]

    # Bootstrap brings a table of each earlier revision up to date.
    for revision in (BINDING, CREATED):
        await _alembic(engine, "downgrade", revision)
        await run_schema_bootstrap(engine)
        assert await _shape(engine) == api


async def test_harness_sessions_schema_on_sqlite(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'harness.db'}")
    try:
        await _exercise(engine)
    finally:
        await engine.dispose()


async def test_harness_sessions_schema_on_postgresql(
    postgres_migration_engine: AsyncEngine,
) -> None:
    await _exercise(postgres_migration_engine)
