"""Shared parts of the federation tests: databases, controller replicas, a scripted network."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import event, func, insert, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

import cognis.core.federation.service as service_module
from cognis.config import CognisConfig, load_config
from cognis.core.agent_registry import REMOTE_CONTACT_AGENT_ID
from cognis.core.federation.discovery import DiscoveryDocument, parse_discovery_document
from cognis.core.federation.identity import InstanceOrigin, canonicalize_origin
from cognis.core.federation.instances import ensure_instance
from cognis.core.federation.key_source import DiscoveryRecord
from cognis.core.federation.keys import FederationKeySet
from cognis.core.federation.service import FederationService
from cognis.core.federation.transport import FederationResponse, FederationUnreachableError
from cognis.core.federation.workers import WAKEUP_KEY
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import Agent, Base, Setting, User

HERE = canonicalize_origin("https://here.example.org")
A = canonicalize_origin("https://a.example.org")
B = canonicalize_origin("https://b.example.org")
C = canonicalize_origin("https://c.example.org")
ALICE = "alice@example.com"
START = datetime(2027, 1, 1, tzinfo=UTC)

_TABLES = (
    "users",
    "settings",
    "coordination_leases",
    "federation_instances",
    "federation_directory_entries",
    "federation_outbox",
    "federation_inbound_sync",
    "federated_principals",
    "federation_grants",
    "federation_inbound_items",
    "federation_user_blocks",
    "a2a_tasks",
    "a2a_remote_tasks",
    "federation_home_links",
    "inbox_notifications",
    "app_channel_deliveries",
)


def _with_parents(names: tuple[str, ...]) -> list[Any]:
    """These tables and every table that they refer to."""
    tables: dict[str, Any] = {}
    waiting = list(names)
    while waiting:
        name = waiting.pop()
        if name not in tables:
            tables[name] = table = Base.metadata.tables[name]
            waiting.extend(key.column.table.name for key in table.foreign_keys)
    return list(tables.values())


@dataclass
class Database:
    """One database that several controllers can open."""

    url: str
    schema: str | None
    engines: list[AsyncEngine] = field(default_factory=list)

    def open(self) -> AsyncEngine:
        """Connect the way another controller process would, with its own pool."""
        if self.schema is None:
            engine = create_engine(self.url)
        else:
            engine = create_async_engine(
                self.url, connect_args={"server_settings": {"search_path": self.schema}}
            )
        self.engines.append(engine)
        return engine


def postgres_url() -> str:
    """Return the test server's URL, or skip the test."""
    url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
    return url.replace("postgresql://", "postgresql+asyncpg://", 1)


@asynccontextmanager
async def database(
    backend: str, tmp_path: Path, *, empty: bool = False, tables: tuple[str, ...] = ()
) -> AsyncIterator[Database]:
    """Yield a private database with the tables that federation uses, and ``tables``.

    Without any if ``empty``.
    """
    admin = None
    if backend == "postgres":
        opened = Database(postgres_url(), f"federation_{uuid.uuid4().hex}")
        admin = create_async_engine(opened.url)
        async with admin.begin() as connection:
            await connection.execute(CreateSchema(opened.schema or ""))
    else:
        opened = Database(f"sqlite+aiosqlite:///{tmp_path}/{uuid.uuid4().hex}.db", None)
    try:
        if not empty:
            async with opened.open().begin() as connection:
                await connection.run_sync(
                    Base.metadata.create_all, tables=_with_parents((*_TABLES, *tables))
                )
                # Chats with agents of other instances refer to it.
                await connection.execute(
                    insert(User).values(email="system@cognis.local", is_active=False)
                )
                await connection.execute(
                    insert(Agent).values(
                        agent_id=REMOTE_CONTACT_AGENT_ID,
                        owner_email="system@cognis.local",
                        name="Agent of another Cognis",
                        agent_type="secondary",
                    )
                )
        yield opened
    finally:
        for engine in opened.engines:
            await engine.dispose()
        if admin is not None:
            async with admin.begin() as connection:
                await connection.execute(DropSchema(opened.schema or "", cascade=True))
            await admin.dispose()


class Clock:
    """The time that federation rows are dated with."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = START
        for module in (
            "instances",
            "outbox",
            "intake",
            "workers",
            "people",
            "directory",
            "grants",
            "incoming",
            "profiles",
            "channels",
        ):
            monkeypatch.setattr(f"cognis.core.federation.{module}.utc_now", lambda: self.now)

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@dataclass(frozen=True)
class Call:
    """One request to another instance."""

    replica: str
    origin: InstanceOrigin
    method: str
    target: str
    # Empty for a request that is not signed.
    subject: str
    body: Any


Respond = Callable[[Call], Awaitable[FederationResponse]]


def answer(status: int, body: Any = None) -> FederationResponse:
    """Build what another instance answers."""
    content = body if isinstance(body, bytes) else json.dumps(body or {}).encode()
    return FederationResponse(status, httpx.Headers(), content)


async def accepts(call: Call) -> FederationResponse:
    """An instance that accepts every event."""
    return answer(202, {"status": "accepted"})


async def unreachable(call: Call) -> FederationResponse:
    """An instance that is down."""
    raise FederationUnreachableError


class Network:
    """Replaces the HTTP client: other instances are functions that answer calls."""

    def __init__(self) -> None:
        self.calls: list[Call] = []
        self.instances: dict[InstanceOrigin, Respond] = {}

    async def request(self, call: Call) -> FederationResponse:
        self.calls.append(call)
        return await self.instances.get(call.origin, accepts)(call)

    def events(self, origin: InstanceOrigin | None = None) -> list[tuple[str, int]]:
        """The resource and version of every event that was sent, in order."""
        return [
            (call.body["resource_id"], call.body["version"])
            for call in self.calls
            if call.method == "POST" and origin in (None, call.origin)
        ]


class Replica:
    """The federation service of one controller process, without its HTTP server."""

    def __init__(self, name: str, engine: AsyncEngine, service: FederationService) -> None:
        self.name = name
        self.engine = engine
        self.service = service
        self.factory = create_session_factory(engine)
        self.factory.configure(info={WAKEUP_KEY: service.wakeup})
        self._holders: dict[Any, asyncio.Task[Any] | None] = {}

        def opened(_: Any, connection: Any, __: Any) -> None:
            self._holders[connection] = asyncio.current_task()

        def closed(_: Any, connection: Any) -> None:
            self._holders.pop(connection, None)

        event.listen(engine.sync_engine, "checkout", opened)
        event.listen(engine.sync_engine, "checkin", closed)

    def holds_connection(self) -> bool:
        """Whether the calling task has a database connection. Others may have one."""
        return asyncio.current_task() in self._holders.values()

    @property
    def runtime(self) -> service_module.FederationRuntime:
        assert self.service.runtime is not None
        return self.service.runtime

    async def set(self, key: str, value: Any) -> None:
        """Change a setting as an administrator does on any replica."""
        async with self.factory() as session:
            await session.merge(
                Setting(key=f"federation.{key}", category="federation", value=value)
            )
            await session.commit()

    async def know(self, *origins: InstanceOrigin) -> dict[InstanceOrigin, str]:
        """Record these instances as known and return their IDs."""
        async with self.factory() as session:
            ids = {origin: await ensure_instance(session, origin) for origin in origins}
            await session.commit()
        return ids

    async def rows(self, table: Any) -> list[Any]:
        async with self.factory() as session:
            return list((await session.scalars(select(table))).all())

    async def count(self, table: Any) -> int:
        async with self.factory() as session:
            return await session.scalar(select(func.count()).select_from(table)) or 0


class Cluster:
    """Controllers that share one database and one scripted network."""

    def __init__(self, db: Database, config: CognisConfig, network: Network, mp: Any) -> None:
        self.db = db
        self._config = config
        self._monkeypatch = mp
        self.network = network
        self.replicas: list[Replica] = []

    async def replica(self, **worker_options: Any) -> Replica:
        """Start another controller."""
        name = f"controller-{len(self.replicas)}"
        network = self.network

        class ScriptedClient:
            def __init__(self, **_: Any) -> None:
                pass

            async def request(
                self, origin: Any, method: str, target: str, *, subject: Any = "", **options: Any
            ) -> FederationResponse:
                body = json.loads(options.get("body") or b"null")
                answered = await network.request(
                    Call(name, origin, method, target, str(subject), body)
                )
                if len(answered.body) > options["max_response_bytes"]:
                    raise FederationUnreachableError
                return answered

            async def fetch_discovery(self, origin: InstanceOrigin) -> DiscoveryDocument:
                raise FederationUnreachableError

            async def aclose(self) -> None:
                pass

        self._monkeypatch.setattr(service_module, "FederationHttpClient", ScriptedClient)
        engine = self.db.open()
        service = await FederationService.start(
            self._config,
            create_session_factory(engine),
            controller_id=name,
            **{"interval_seconds": 0.05, **worker_options},
        )
        replica = Replica(name, engine, service)
        self.replicas.append(replica)
        return replica

    async def close(self) -> None:
        for replica in self.replicas:
            await replica.service.aclose()


def config(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> CognisConfig:
    """The configuration of an instance that can federate."""
    monkeypatch.setenv("COGNIS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("COGNIS_PUBLIC_BASE_URL", HERE)
    monkeypatch.delenv("COGNIS_REQUIRE_EXTERNAL_CRYPTO", raising=False)
    loaded = load_config()
    loaded.federation_keys_path.parent.mkdir(parents=True, exist_ok=True)
    loaded.federation_keys_path.write_bytes(FederationKeySet.generate().to_json())
    return loaded


async def add_person(
    factory: async_sessionmaker[Any], email: str, username: str, **extra: Any
) -> None:
    """Create a local account."""
    async with factory() as session:
        session.add(User(email=email, username=username, **{"role": "user", **extra}))
        await session.commit()


def record(origin: InstanceOrigin, fetched_at: int, software: str = "1") -> DiscoveryRecord:
    """A discovery record, written out as another instance would publish it."""
    key = {
        "kty": "EC",
        "crv": "P-256",
        # The public key of RFC 7517, appendix A.1.
        "x": "MKBCTNIcKUSDii11ySs3526iDZ8AiTo7Tu6KPAqv7D4",
        "y": "4Etl6SRW2YiLUrN5vfvVHuhp7x8PxltmWWlbbM4IFyM",
        "kid": "k1",
        "use": "sig",
        "alg": "ES256",
    }
    document = {
        "origin": origin,
        "software": {"name": "cognis", "version": software},
        "federation_api_versions": [1],
        "a2a_protocol_versions": [],
        "keys": [key],
        "endpoints": {"federation": "/federation/v1", "a2a": "/a2a/v1"},
    }
    parsed = parse_discovery_document(json.dumps(document).encode(), fetched_from=origin)
    return DiscoveryRecord(parsed, fetched_at)
