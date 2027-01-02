"""Revision 258 on a real revision-257 database, migration first or bootstrap first."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from cognis.bootstrap import run_schema_bootstrap
from cognis.store.models import InferenceRoute, LLMProvider, ModelRouting

PREVIOUS = "257_system_notices_and_doctor"
REVISION = "258_model_grades_discovery"
TARGETS = [
    {"provider_id": "p1", "model": "gpt-6.1-terra"},
    {"provider_id": "p2", "model": "oa/gpt-6.1-terra"},
]


@pytest.fixture(params=["sqlite", "postgresql"])
def database(request, tmp_path: Path) -> AsyncEngine:
    if request.param == "postgresql":
        return request.getfixturevalue("postgres_migration_engine")
    return create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/grades.db")


@pytest_asyncio.fixture
async def engine(database: AsyncEngine) -> AsyncIterator[AsyncEngine]:
    yield database
    if database.dialect.name == "sqlite":
        await database.dispose()


def _alembic(connection: Any, action: str, revision: str) -> None:
    config = Config("cognis/store/migrations/alembic.ini")
    config.set_main_option("sqlalchemy.url", str(connection.engine.url))
    config.config_file_name = None
    config.attributes["connection"] = connection
    getattr(command, action)(config, revision)


async def _migrate(engine: AsyncEngine, action: str, revision: str) -> None:
    async with engine.connect() as connection:
        await connection.run_sync(_alembic, action, revision)
        await connection.commit()


async def _database_before(engine: AsyncEngine) -> None:
    await _migrate(engine, "upgrade", PREVIOUS)
    async with engine.begin() as connection:
        for provider_id in ("p1", "p2"):
            await connection.execute(
                sa.insert(LLMProvider.__table__).values(
                    provider_id=provider_id,
                    display_name=provider_id,
                    location="cloud",
                    backend="litellm",
                    owner_email="system@cognis.local",
                    config={"preset": "openai"},
                )
            )
        await connection.execute(
            sa.insert(InferenceRoute.__table__).values(
                route_id="iroute_review",
                owner_email="system@cognis.local",
                name="review",
                revision=3,
                config={"name": "review", "targets": TARGETS},
            )
        )
        await connection.execute(
            sa.insert(ModelRouting.__table__).values(
                route_id="route_default",
                task_type="default",
                owner_email="system@cognis.local",
                provider_id="p1",
                model="gpt-6.1-terra",
                config={"reasoning_effort": "high"},
            )
        )


def _json(value: Any) -> Any:
    import json

    return json.loads(value) if isinstance(value, str) else value


async def _assert_upgraded(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:

        def columns(sync: Any) -> dict[str, set[str]]:
            inspector = sa.inspect(sync)
            return {
                table: {column["name"] for column in inspector.get_columns(table)}
                for table in (
                    "inference_routes",
                    "model_routing",
                    "model_discovery_state",
                    "model_offers",
                    "provider_model_presence",
                )
            }

        found = await connection.run_sync(columns)
        route = (
            await connection.execute(
                sa.text(
                    "SELECT revision, config, selection FROM inference_routes "
                    "WHERE route_id = 'iroute_review'"
                )
            )
        ).one()
        role = (
            await connection.execute(
                sa.text(
                    "SELECT provider_id, model, config, selection FROM model_routing "
                    "WHERE route_id = 'route_default'"
                )
            )
        ).one()
    assert "selection" in found["inference_routes"] and "selection" in found["model_routing"]
    assert {"claim_token", "claim_until"} <= found["model_discovery_state"]
    assert {"subject_revision", "dedupe_key"} <= found["model_offers"]
    # Existing rows keep their targets, provider and effort, and stay pinned.
    assert (route[0], _json(route[1])["targets"], route[2]) == (3, TARGETS, None)
    assert (role[0], role[1], _json(role[2]), role[3]) == (
        "p1",
        "gpt-6.1-terra",
        {"reasoning_effort": "high"},
        None,
    )
    offer = sa.text(
        "INSERT INTO model_offers (offer_id, owner_email, kind, subject_type, subject_ref, "
        "subject_label, from_model, status, dedupe_key, created_at) VALUES "
        "(:id, 'a@example.com', 'update', 'role', 'default', 'Default', 'm1', 'open', 'k', "
        "CURRENT_TIMESTAMP)"
    )
    async with engine.begin() as connection:
        await connection.execute(offer, {"id": "o1"})
    with pytest.raises(IntegrityError):
        async with engine.begin() as connection:
            await connection.execute(offer, {"id": "o2"})
    presence = sa.text(
        "INSERT INTO provider_model_presence (provider_id, model_id, first_seen_at, "
        "last_seen_at, consecutive_misses, source) VALUES "
        "(:provider, 'm1', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 0, 'live')"
    )
    async with engine.begin() as connection:
        await connection.execute(presence, {"provider": "p1"})
    with pytest.raises(IntegrityError):
        async with engine.begin() as connection:
            await connection.execute(presence, {"provider": "p1"})


async def _head(engine: AsyncEngine) -> str:
    async with engine.connect() as connection:
        return (
            await connection.execute(sa.text("SELECT version_num FROM alembic_version"))
        ).scalar_one()


@pytest.mark.asyncio
async def test_migration_first_then_bootstrap(engine: AsyncEngine) -> None:
    await _database_before(engine)
    await _migrate(engine, "upgrade", REVISION)
    await run_schema_bootstrap(engine)
    await run_schema_bootstrap(engine)
    assert await _head(engine) == REVISION
    await _assert_upgraded(engine)
    await _migrate(engine, "downgrade", PREVIOUS)
    async with engine.connect() as connection:
        tables = await connection.run_sync(lambda sync: set(sa.inspect(sync).get_table_names()))
        kept = (
            await connection.execute(
                sa.text("SELECT model FROM model_routing WHERE route_id = 'route_default'")
            )
        ).scalar_one()
    assert "model_offers" not in tables and kept == "gpt-6.1-terra"


@pytest.mark.asyncio
async def test_bootstrap_first_then_migration(engine: AsyncEngine) -> None:
    await _database_before(engine)
    # A new controller starts before anyone runs the migration.
    await run_schema_bootstrap(engine)
    await run_schema_bootstrap(engine)
    await _migrate(engine, "upgrade", REVISION)
    assert await _head(engine) == REVISION
    await _assert_upgraded(engine)
