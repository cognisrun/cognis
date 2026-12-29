"""A real Cognis store for package tests: bootstrapped DB, artifact store and SQL runtime.

Everything here is synthetic. ``backend`` is ``sqlite`` or ``postgres``; the
PostgreSQL variant uses a private schema of ``COGNIS_TEST_POSTGRES_URL`` and
skips without it.

Cognis Store is turned off in every environment, and ``official_store`` is a
client whose transport fails the test if it is ever called. Store tests turn it
on and build their own client against a fixture store.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest import mock

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from cognis.artifacts.store import ArtifactStore, ArtifactStoreConfig
from cognis.bootstrap import run_schema_bootstrap
from cognis.core.evaluation_runtime import EvaluationRuntime
from cognis.core.packages.store_client import OfficialStoreClient, StoreTransport
from cognis.core.rich_data import RichDataService
from cognis.settings_schema import OFFICIAL_STORE_ENABLED_KEY
from cognis.store.database import create_engine, create_session_factory
from cognis.store.queries import create_agent, create_conversation, create_user, upsert_setting


@contextmanager
def as_before_apps_owned_their_resources() -> Iterator[None]:
    """Edit an app's schedules, workflows and documents, and move its documents to Trash,
    as owners could before installed apps owned them: drift that plans of existing setups
    must still handle."""

    async def nobody(*args: Any, **kwargs: Any) -> None:
        return None

    async def unused(*args: Any, **kwargs: Any) -> list[Any]:
        return []

    with (
        mock.patch("cognis.core.workflow_management.structure_owner", nobody),
        mock.patch("cognis.core.schedule_management.structure_owner", nobody),
        mock.patch("cognis.core.deliverable_writes.structure_owner", nobody),
        mock.patch("cognis.core.content_dependencies._app_uses", unused),
    ):
        yield


OWNER = "alice@example.org"
OTHER = "bob@example.org"
VIEWER = "carol@example.org"
# The owner's primary agents, and one agent of another person.
ATLAS, BROOK, CEDAR, DUNE = "atlas", "brook", "cedar", "dune"
STRANGER = "ember"


@dataclass
class PackageEnv:
    """One isolated Cognis store with users, agents and a chat per agent."""

    engine: AsyncEngine
    factory: async_sessionmaker[Any]
    store: ArtifactStore
    runtime: EvaluationRuntime
    conversations: dict[str, str]
    official_store: OfficialStoreClient


def _no_store_requests(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected Cognis Store request: {request.url.path}")


async def set_store_enabled(env: PackageEnv, enabled: bool) -> None:
    """Turn Cognis Store on or off, as an admin would."""
    async with env.factory() as db:
        await upsert_setting(db, OFFICIAL_STORE_ENABLED_KEY, enabled, "packages")
        await db.commit()


@asynccontextmanager
async def package_env(tmp_path: Path, backend: str = "sqlite") -> AsyncIterator[PackageEnv]:
    """Yield a bootstrapped store; drop it afterwards."""
    control = None
    schema = f"packages_{uuid.uuid4().hex}"
    if backend == "postgres":
        url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
        control = create_async_engine(url, poolclass=NullPool)
        async with control.begin() as db:
            await db.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_async_engine(
            url, poolclass=NullPool, connect_args={"server_settings": {"search_path": schema}}
        )
    else:
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'cognis.db'}")
    runtime = EvaluationRuntime()
    try:
        await run_schema_bootstrap(engine)
        factory = create_session_factory(engine)
        store = ArtifactStore(
            ArtifactStoreConfig(
                path=str(tmp_path / "objects"),
                base_url="https://packages.example.org",
                signing_secret=uuid.uuid4().hex,
            )
        )
        rich_data = RichDataService(factory, store, runtime)
        factory.configure(info={"rich_data_service": rich_data})
        conversations = {}
        async with factory() as db:
            await create_user(db, OWNER, "Alice", "!")
            await create_user(db, OTHER, "Bob", "!")
            await create_user(db, VIEWER, "Carol", "!", role="viewer")
            for agent_id in (ATLAS, BROOK, CEDAR, DUNE):
                await create_agent(
                    db, agent_id=agent_id, owner_email=OWNER, name=agent_id, status="active"
                )
                conversation = await create_conversation(db, OWNER, agent_id, "web")
                conversations[agent_id] = conversation.conversation_id
            await create_agent(
                db, agent_id=STRANGER, owner_email=OTHER, name=STRANGER, status="active"
            )
            await upsert_setting(db, OFFICIAL_STORE_ENABLED_KEY, False, "packages")
            await db.commit()
        official_store = OfficialStoreClient(
            factory, StoreTransport(factory, httpx.MockTransport(_no_store_requests))
        )
        try:
            yield PackageEnv(engine, factory, store, runtime, conversations, official_store)
        finally:
            await official_store.aclose()
            await rich_data.close()
    finally:
        await runtime.close()
        await engine.dispose()
        if control is not None:
            async with control.begin() as db:
                await db.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await control.dispose()
