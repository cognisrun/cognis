"""MCP servers with stored values: the real controller code, the real executor runner, a fake vault.

Only the socket between controller and executor and the vault's HTTP transport are replaced. The
MCP server is a real process (``mcp_probe_server.py``) that takes a port and a lock file.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from cognis.api.executor_runtime import _persist_runtime_state, reconcile_executor
from cognis.api.executor_ws import _fast_resume_runtime_state, _ready_runtime_metadata
from cognis.api.mcp_value_watch import MCPValueWatcher
from cognis.bootstrap import bootstrap_runtime
from cognis.config import load_config
from cognis.core.mcp_values import ExecutorMCPRuntime
from cognis.executor.runner import ExecutorRunner
from cognis.models.tool import ExecutorCapabilities, ExecutorConfig
from cognis.providers.credentials.encrypted_db import EncryptedDBCredentialsProvider
from cognis.providers.credentials.external import VaultwardenCredentialSource
from cognis.providers.credentials.vaultwarden_connection import VaultwardenConnections
from cognis.providers.secrets.encrypted_db import EncryptedDBSecretsProvider
from cognis.security import create_password_hasher
from cognis.store.models import ExecutorRow
from cognis.store.queries import (
    create_agent,
    create_executor,
    create_mcp_server,
    create_user,
    get_agent,
    get_executor_row,
    get_mcp_server,
    update_agent,
)
from tests.unit.store_connections import add_store_connection
from tests.unit.vaultwarden_fake import FakeServer, enc_string

ALICE = "alice@example.com"
BOB = "bob@example.com"
AGENT = "agent-1"
EXECUTOR = "exec-1"
CONNECTION = "home"
PROBE = Path(__file__).with_name("mcp_probe_server.py")


class RpcError(RuntimeError):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


class BridgedExecutor:
    """The connection interface of an executor whose runner lives in this process."""

    def __init__(self, *, replaces: bool = True, runner: ExecutorRunner | None = None) -> None:
        self.runner = runner or ExecutorRunner(
            ExecutorConfig(executor_id=EXECUTOR, controller_token="unused")
        )
        self.capabilities = ExecutorCapabilities(
            mcp_credential_bindings=True, mcp_server_replace=replaces
        )
        self.connected = True
        # The executor does its work, but the connection is gone before it can answer.
        self.lose_replies = False
        self.methods: list[str] = []
        self.sent: list[dict[str, Any]] = []
        self._frames: list[dict[str, Any]] = []

    async def send(self, payload: str) -> None:
        self._frames.append(json.loads(payload))

    async def rpc_call(
        self, method: str, params: dict[str, Any], timeout: float | None = None, **_: Any
    ) -> dict[str, Any]:
        handlers = {
            "executor.configure": self.runner._handle_configure,
            "executor.mcp.retry": self.runner._handle_mcp_retry,
            "executor.mcp.reload_credentials": self.runner._handle_mcp_credential_reload,
        }
        if self.capabilities.mcp_server_replace:
            handlers["executor.mcp.replace_server"] = self.runner._handle_mcp_server_replace
        self.methods.append(method)
        if method not in handlers:
            raise RpcError(-32601, f"Unknown method: {method}")
        wire = json.loads(json.dumps(params))
        self.sent.append({"method": method, "params": wire})
        message_id = uuid.uuid4().hex
        # As in the real executor, a caller that goes away does not stop the work.
        await asyncio.shield(asyncio.create_task(handlers[method](self, message_id, wire)))
        if self.lose_replies:
            raise ConnectionError("the connection was closed")
        reply = next(frame for frame in self._frames if frame.get("id") == message_id)
        if "error" in reply:
            raise RpcError(reply["error"]["code"], reply["error"]["message"])
        return dict(reply["result"])

    async def call(self, tool_suffix: str, **arguments: Any) -> Any:
        """Call a tool of the probe server as the executor would."""

        name = next(
            name for name in self.runner._tool_handlers if name.endswith(f"__{tool_suffix}")
        )
        return await self.runner._tool_handlers[name](
            arguments, SimpleNamespace(runtime_metadata={})
        )

    def tool_names(self) -> set[str]:
        return {
            tool.name
            for tool in self.runner._configured_tool_definitions
            if tool.source.type == "local_mcp"
        }


class _WebSockets:
    def __init__(self) -> None:
        self.connections: dict[str, Any] = {}
        # Connected to another replica: visible, but not owned here.
        self.forwarded: dict[str, Any] = {}

    def get_connection(self, executor_id: str) -> Any:
        return self.connections.get(executor_id) or self.forwarded.get(executor_id)

    def get_local_connection(self, executor_id: str) -> Any:
        return self.connections.get(executor_id)

    def local_executor_ids(self) -> list[str]:
        return list(self.connections)

    def mark_ready(self, *_: Any, **__: Any) -> bool:
        return True


class Env(SimpleNamespace):
    session_factory: Any
    credentials: EncryptedDBCredentialsProvider
    secrets: EncryptedDBSecretsProvider
    providers: Any
    connections: VaultwardenConnections
    vault: FakeServer
    websocket: _WebSockets
    app: Any
    clock: list[float]
    tmp_path: Path
    key_path: str
    build_replica: Callable[[], tuple[Any, Any]]

    def vault_item(self, name: str = "Weather API", **login: str) -> str:
        return self.vault.add(
            self.vault.legacy_cipher(
                name=name, login={"username": "alice", "password": "first-key", **login}
            )
        )

    def rotate(self, item_id: str, value: str) -> None:
        """Change the item's password in the vault, as its owner would in the vault's app."""

        cipher = next(item for item in self.vault.ciphers if item["id"] == item_id)
        cipher["login"]["password"] = enc_string(self.vault.org_key, value.encode())
        self.vault.revision += 1
        self.clock[0] += 31

    async def link(self, item_id: str, credential_id: str = "weather") -> None:
        await self.credentials.link_external_credential(
            credential_id=credential_id,
            user_email=ALICE,
            source="vaultwarden",
            external_ref={"connection_id": CONNECTION, "item_id": item_id},
            kind="username_password",
            label="Weather API",
        )

    async def builtin(self, value: str, credential_id: str = "weather", **kwargs: Any) -> None:
        await self.credentials.upsert_credential(
            credential_id=credential_id,
            user_email=kwargs.pop("user_email", ALICE),
            kind="token",
            label="Weather API",
            payload={"token": value},
            **kwargs,
        )

    async def server(self, server_id: str = "mcp-1", **values: Any) -> None:
        """Store an MCP server and assign it to the executor."""

        async with self.session_factory() as session:
            await create_mcp_server(
                session,
                **{
                    "server_id": server_id,
                    "name": "Weather",
                    "transport": "stdio",
                    "owner_email": ALICE,
                    **values,
                },
            )
            await session.commit()
        await self.assign(server_id)

    def probe(self, **env: str) -> dict[str, Any]:
        """A stdio server that holds a port and a lock file while it runs."""

        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        return {
            "command": sys.executable,
            "args": [str(PROBE)],
            "env": {
                "PROBE_PORT": str(port),
                "PROBE_LOCK": str(self.tmp_path / "probe.lock"),
                "PROBE_LOG": str(self.tmp_path / "probe.log"),
                **env,
            },
        }

    def probe_log(self) -> list[str]:
        """``start``/``stop``/``busy`` lines of every probe process, in order."""

        path = self.tmp_path / "probe.log"
        return path.read_text().split() if path.exists() else []

    async def assign(self, *server_ids: str) -> None:
        async with self.session_factory() as session:
            row = await get_executor_row(session, EXECUTOR)
            current = list((row.config or {}).get("mcp_server_ids", []))
            await session.execute(
                update(ExecutorRow)
                .where(ExecutorRow.executor_id == EXECUTOR)
                .values(
                    config={"mcp_server_ids": [*current, *server_ids]},
                    desired_config_version=int(row.desired_config_version or 0) + 1,
                )
            )
            await session.commit()

    async def connect(self, *, replaces: bool = True) -> BridgedExecutor:
        """Connect an executor and configure it, as after ``executor.ready``."""

        executor = BridgedExecutor(replaces=replaces)
        self.websocket.connections[EXECUTOR] = executor
        self.executors.append(executor)
        assert await reconcile_executor(self.app, EXECUTOR, connection=executor)
        return executor

    def replica(self) -> Env:
        """Another controller on the same database and vault, with its own vault sign-in."""

        providers, app = self.build_replica()
        return Env(
            **{
                **vars(self),
                "credentials": providers.credentials,
                "secrets": providers.secrets,
                "providers": providers,
                "websocket": providers.executor.websocket,
                "app": app,
            }
        )

    async def take_over(self, previous: Env, executor: BridgedExecutor) -> BridgedExecutor:
        """The same executor process reconnects to this replica, as ``executor.ready`` does."""

        report = await executor.runner._current_capability_report()
        ready = json.loads(json.dumps(executor.runner._build_ready_params(None, report)))
        previous.websocket.connections.pop(EXECUTOR)
        state = _fast_resume_runtime_state(ready)
        assert state is not None
        row = await self.executor_row()
        await _persist_runtime_state(
            self.app,
            EXECUTOR,
            runtime_state=state,
            applied_config_version=ready["config_version"],
            runtime_metadata=_ready_runtime_metadata(
                row,
                environment=ready["environment"],
                platform=ready["platform"],
                resource_snapshot=None,
                mcp_credential_revisions=ready["mcp_credential_revisions"],
                observed_capabilities=ready["observed_capabilities"],
                received_at=datetime.now(UTC),
            ),
        )
        connection = BridgedExecutor(
            replaces=executor.capabilities.mcp_server_replace, runner=executor.runner
        )
        self.websocket.connections[EXECUTOR] = connection
        assert await reconcile_executor(self.app, EXECUTOR, connection=connection)
        assert connection.methods == []
        return connection

    def watcher(self) -> MCPValueWatcher:
        return MCPValueWatcher(self.app, clock=lambda: self.clock[0])

    async def executor_row(self) -> ExecutorRow:
        async with self.session_factory() as session:
            return await get_executor_row(session, EXECUTOR)

    async def metadata(self) -> dict[str, Any]:
        return dict((await self.executor_row()).runtime_metadata or {})

    async def server_row(self, server_id: str = "mcp-1") -> Any:
        async with self.session_factory() as session:
            return await get_mcp_server(session, server_id, include_shared=True)

    async def resolve(self) -> ExecutorMCPRuntime:
        from cognis.api.executor_ws import _resolve_executor_mcp_payload

        return await _resolve_executor_mcp_payload(await self.executor_row(), self.providers)

    async def grant(self, *credential_ids: str, secrets: tuple[str, ...] = ()) -> None:
        async with self.session_factory() as session:
            agent = await get_agent(session, AGENT)
            await update_agent(
                session,
                AGENT,
                updates={
                    "permissions": {
                        **(agent.permissions or {}),
                        "allowed_credentials": list(credential_ids),
                        "allowed_secrets": list(secrets),
                    }
                },
            )
            await session.commit()

    async def viewed(self) -> list[str]:
        """Items the vault was told somebody opened."""

        await asyncio.sleep(0.05)
        return [str(event["cipherId"]) for event in self.vault.events]


@pytest.fixture(name="backend")
def backend_fixture() -> str:
    """The database of ``env``; a test overrides it with ``parametrize("backend", ...)``."""

    return "sqlite"


@pytest_asyncio.fixture(name="env")
async def env_fixture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, backend: str
) -> AsyncIterator[Env]:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    admin = None
    database = f"mcp_vault_{uuid.uuid4().hex}"
    if backend == "postgres":
        url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        base = make_url(url).set(drivername="postgresql+asyncpg")
        admin = create_async_engine(base, isolation_level="AUTOCOMMIT")
        async with admin.connect() as connection:
            await connection.execute(text(f'CREATE DATABASE "{database}"'))
        monkeypatch.setenv(
            "DATABASE_URL", base.set(database=database).render_as_string(hide_password=False)
        )
    config = load_config()
    _, engine, factory, _ = await bootstrap_runtime(config, create_password_hasher())
    async with factory() as session:
        for email, role in ((ALICE, "user"), (BOB, "user")):
            await create_user(session, email=email, name=email, password_hash="h", role=role)
        await create_agent(
            session, agent_id=AGENT, owner_email=ALICE, name="Agent", status="active"
        )
        await create_executor(
            session,
            executor_id=EXECUTOR,
            name="Workstation",
            executor_type="websocket",
            config={},
            owner_email=ALICE,
        )
        await session.commit()
    vault = FakeServer()
    clock = [1000.0]
    opened: list[VaultwardenConnections] = []

    def build_replica() -> tuple[Any, Any]:
        credentials = EncryptedDBCredentialsProvider(factory, str(config.secrets_key_path))
        connections = VaultwardenConnections(
            session_factory=factory,
            read_account=credentials.read_owner_credential,
            replica_id=f"unit-replica-{len(opened)}",
            clock=lambda: clock[0],
            sleep=lambda _: asyncio.sleep(3600),
            http_client_factory=lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(vault.handler)
            ),
            flush_delay=0.0,
        )
        opened.append(connections)
        credentials.register_external_source(
            "vaultwarden", VaultwardenCredentialSource(connections)
        )
        providers = SimpleNamespace(
            _session_factory=factory,
            credentials=credentials,
            secrets=EncryptedDBSecretsProvider(factory, str(config.secrets_key_path)),
            executor=SimpleNamespace(websocket=_WebSockets()),
        )
        return providers, SimpleNamespace(
            state=SimpleNamespace(session_factory=factory, providers=providers)
        )

    providers, app = build_replica()
    await add_store_connection(providers.credentials, factory, ALICE, CONNECTION)
    executors: list[BridgedExecutor] = []
    try:
        yield Env(
            session_factory=factory,
            credentials=providers.credentials,
            secrets=providers.secrets,
            providers=providers,
            connections=opened[0],
            vault=vault,
            websocket=providers.executor.websocket,
            app=app,
            clock=clock,
            tmp_path=tmp_path,
            key_path=str(config.secrets_key_path),
            executors=executors,
            build_replica=build_replica,
        )
    finally:
        for executor in executors:
            await executor.runner._close_mcp_clients()
        for connections in opened:
            await connections.aclose()
        await engine.dispose()
        if admin is not None:
            async with admin.connect() as connection:
                await connection.execute(text(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)'))
            await admin.dispose()


@pytest.fixture(name="http_clients")
def http_clients_fixture(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every HTTP MCP client the executor connected, with the headers it was given.

    The server behind them refuses a token that contains ``rejected``.
    """

    import cognis.mcp_runtime as mcp_runtime

    opened: list[Any] = []

    class Client(mcp_runtime.StreamableHTTPMCPClient):
        async def connect(self) -> None:
            self.closed = False
            opened.append(self)
            if "rejected" in self.headers["Authorization"]:
                raise mcp_runtime.MCPClientError(
                    self.config.name,
                    "initialize",
                    "Refused.",
                    error_class="http_error",
                    status_code=401,
                )

        async def list_tools(self) -> list[dict[str, Any]]:
            return [{"name": "key", "description": "key", "inputSchema": {"type": "object"}}]

        async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
            assert not self.closed
            return self.headers["Authorization"]

        async def close(self, *, suppress_cancelled: bool = False) -> None:
            self.closed = True

    monkeypatch.setattr(mcp_runtime, "StreamableHTTPMCPClient", Client)
    return opened
