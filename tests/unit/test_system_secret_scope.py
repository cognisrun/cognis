"""System secrets belong to the instance: only its own configuration may name them."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import delete, select

from cognis.bootstrap import bootstrap_runtime
from cognis.channels.manager import ChannelExecutorNotAllowed, ChannelManager
from cognis.config import load_config
from cognis.core.credential_grants import remove_secret_grants
from cognis.core.events import EventBus
from cognis.models.agent import AgentDefinition, AgentPermissions
from cognis.models.channel import ChannelAccountConfig
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.secrets.encrypted_db import EncryptedDBSecretsProvider
from cognis.providers.secrets.protocol import SystemSecretNotAvailable
from cognis.security import create_password_hasher
from cognis.store.models import Agent, ChannelAccountRow, ExecutorRow, Secret
from cognis.store.queries import create_agent, create_user

pytestmark = pytest.mark.asyncio

ALICE = "alice@example.com"
ADMIN = "admin@example.com"
NAME = "shared-key"
SYSTEM_VALUE = "synthetic-system-value"
OWN_VALUE = "synthetic-own-value"


class Store:
    def __init__(self, session_factory: Any, secrets: EncryptedDBSecretsProvider) -> None:
        self.session_factory = session_factory
        self.secrets = secrets


@pytest.fixture
async def store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Store]:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    config = load_config()
    _, engine, session_factory, _ = await bootstrap_runtime(config, create_password_hasher())
    async with session_factory() as session:
        for email, role in ((ALICE, "user"), (ADMIN, "admin")):
            await create_user(session, email=email, name=email, password_hash="x", role=role)
            await create_agent(
                session,
                agent_id=f"agent-{role}",
                owner_email=email,
                name="Agent",
                status="active",
                permissions={"allowed_secrets": [NAME]},
            )
        await session.commit()
    secrets = EncryptedDBSecretsProvider(session_factory, str(config.secrets_key_path))
    await secrets.set_secret(NAME, SYSTEM_VALUE, SYSTEM_USER_EMAIL, scope="system")
    yield Store(session_factory, secrets)
    await engine.dispose()


def assert_refused(error: BaseException) -> None:
    assert NAME in str(error)
    assert "Store your own secret" in str(error)
    assert SYSTEM_VALUE not in str(error)


@pytest.mark.parametrize(
    ("owner", "is_system", "runner", "shared"),
    [
        (ALICE, False, ALICE, False),
        (ADMIN, False, ADMIN, False),
        # A shipped agent has no allowed_secrets of its own; these come from a user's override.
        (SYSTEM_USER_EMAIL, True, ALICE, False),
        (SYSTEM_USER_EMAIL, False, ALICE, True),
    ],
)
async def test_allowed_secrets_of_an_agent(
    store: Store, owner: str, is_system: bool, runner: str, shared: bool
) -> None:
    agent = AgentDefinition(
        agent_id="agent-user",
        owner_email=owner,
        name="Agent",
        is_system=is_system,
        permissions=AgentPermissions(allowed_secrets=[NAME]),
    )

    if shared:
        assert await store.secrets.resolve_for_execution(agent, runner) == {NAME: SYSTEM_VALUE}
        return
    with pytest.raises(SystemSecretNotAvailable) as refused:
        await store.secrets.resolve_for_execution(agent, runner)
    assert_refused(refused.value)

    await store.secrets.set_secret(NAME, OWN_VALUE, runner)
    assert await store.secrets.resolve_for_execution(agent, runner) == {NAME: OWN_VALUE}


class Adapter:
    def __init__(self) -> None:
        self.credentials: dict[str, str] | None = None
        self.channel_type = "signal"

    async def start(self, config: Any, credentials: dict[str, str], on_message: Any) -> None:
        self.credentials = credentials

    async def stop(self) -> None:
        pass

    async def sync_profile(self, profile: Any) -> None:
        pass


@pytest.mark.parametrize(
    ("owner", "shared"), [(ALICE, False), (ADMIN, False), (SYSTEM_USER_EMAIL, True)]
)
async def test_channel_credentials(
    store: Store, monkeypatch: pytest.MonkeyPatch, owner: str, shared: bool
) -> None:
    adapter = Adapter()
    monkeypatch.setattr("cognis.channels.manager._create_adapter", lambda _: adapter)
    config = ChannelAccountConfig(
        account_id="channel-1",
        channel_type="signal",
        display_name="Signal",
        credential_refs={"password": NAME},
        agent_id="agent-user",
        user_email=owner,
    )
    async with store.session_factory() as session:
        session.add(
            ChannelAccountRow(
                account_id=config.account_id,
                channel_type=config.channel_type,
                display_name=config.display_name,
                credential_refs=config.credential_refs,
                agent_id=config.agent_id,
                user_email=owner,
                enabled=True,
            )
        )
        await session.commit()
    manager = ChannelManager(
        session_factory=store.session_factory,
        inbound_pipeline=None,  # type: ignore[arg-type]
        secrets_provider=store.secrets,
        artifact_store=None,
        event_bus=EventBus(),
    )
    try:
        if shared:
            await manager.start_account(config)
            assert adapter.credentials is not None
            assert adapter.credentials["password"] == SYSTEM_VALUE
            return
        with pytest.raises(SystemSecretNotAvailable) as refused:
            await manager.start_account(config)
        assert_refused(refused.value)
        # Nothing was started, so nothing was sent.
        assert adapter.credentials is None

        await store.secrets.set_secret(NAME, OWN_VALUE, owner)
        await manager.start_account(config)
        assert adapter.credentials is not None
        assert adapter.credentials["password"] == OWN_VALUE
    finally:
        await manager.stop_all()


class ExecutorConnection:
    def __init__(self, executor_id: str) -> None:
        self.executor_id = executor_id
        self.sent: list[dict[str, Any]] = []

    async def rpc_call(self, method: str, params: dict[str, Any], timeout: float = 0) -> Any:
        if method == "channel.start":
            self.sent.append(params)
        return {}

    def register_channel_callback(self, account_id: str, **callbacks: Any) -> None:
        pass

    def unregister_channel_callback(self, account_id: str) -> None:
        pass


class Executors:
    """Connected executors of this controller, in the order it would pick them."""

    def __init__(self, *executor_ids: str) -> None:
        self.connections = {key: ExecutorConnection(key) for key in executor_ids}

    def iter_local_ready_handles(self) -> tuple[Any, ...]:
        return tuple(
            SimpleNamespace(executor_id=key, capabilities=SimpleNamespace(channels=True))
            for key in self.connections
        )

    def get_connection(self, executor_id: str) -> ExecutorConnection | None:
        return self.connections.get(executor_id)

    def get_local_connection(self, executor_id: str) -> ExecutorConnection | None:
        return self.connections.get(executor_id)


@pytest.mark.parametrize(
    ("owner", "executor_id", "runs_on"),
    [
        # The instance's channel never goes to a person's executor, also when that one comes first.
        (SYSTEM_USER_EMAIL, None, "instance"),
        (SYSTEM_USER_EMAIL, "alice-laptop", None),
        # A person's channel runs on executors of the instance and on the person's own only.
        (ALICE, "alice-laptop", "alice-laptop"),
        (ALICE, "instance", "instance"),
        (ALICE, "admin-laptop", None),
        (ADMIN, None, "admin-laptop"),
    ],
)
async def test_channel_credentials_go_only_to_executors_their_owner_may_read(
    store: Store, owner: str, executor_id: str | None, runs_on: str | None
) -> None:
    executors = Executors("alice-laptop", "admin-laptop", "instance")
    if owner != SYSTEM_USER_EMAIL:
        await store.secrets.set_secret(NAME, OWN_VALUE, owner)
    config = ChannelAccountConfig(
        account_id="channel-1",
        channel_type="signal",
        display_name="Signal",
        credential_refs={"password": NAME},
        agent_id="agent-user",
        user_email=owner,
        adapter_location="executor",
        executor_id=executor_id,
    )
    async with store.session_factory() as session:
        for key, executor_owner in (
            ("alice-laptop", ALICE),
            ("admin-laptop", ADMIN),
            ("instance", SYSTEM_USER_EMAIL),
        ):
            session.add(
                ExecutorRow(
                    executor_id=key, name=key, owner_email=executor_owner, executor_type="websocket"
                )
            )
        await session.flush()
        session.add(
            ChannelAccountRow(
                account_id=config.account_id,
                channel_type=config.channel_type,
                display_name=config.display_name,
                credential_refs=config.credential_refs,
                agent_id=config.agent_id,
                user_email=owner,
                enabled=True,
                adapter_location="executor",
                executor_id=executor_id,
            )
        )
        await session.commit()
    manager = ChannelManager(
        session_factory=store.session_factory,
        inbound_pipeline=None,  # type: ignore[arg-type]
        secrets_provider=store.secrets,
        artifact_store=None,
        event_bus=EventBus(),
        ws_provider=executors,
    )
    try:
        if runs_on is None:
            with pytest.raises(ChannelExecutorNotAllowed) as refused:
                await manager.start_account(config)
            assert executor_id is not None and executor_id in str(refused.value)
            assert SYSTEM_VALUE not in str(refused.value)
        else:
            await manager.start_account(config)
        expected = SYSTEM_VALUE if owner == SYSTEM_USER_EMAIL else OWN_VALUE
        for key, connection in executors.connections.items():
            passwords = [call["credentials"]["password"] for call in connection.sent]
            assert passwords == ([expected] if key == runs_on else [])
    finally:
        await manager.stop_all()


@pytest.mark.parametrize(("credential_owner", "started"), [(ALICE, True), (ADMIN, False)])
async def test_a_channel_account_uses_its_owners_own_credential(
    store: Store, credential_owner: str, started: bool
) -> None:
    from cognis.providers.credentials.encrypted_db import EncryptedDBCredentialsProvider

    # An app's setup refers to a credential of the account's owner, never a secret name.
    credentials = EncryptedDBCredentialsProvider(
        store.session_factory, str(load_config().secrets_key_path)
    )
    await credentials.upsert_credential(
        credential_id="bot",
        user_email=credential_owner,
        kind="token",
        label="Bot",
        payload={"token": OWN_VALUE},
    )
    executors = Executors("alice-laptop")
    config = ChannelAccountConfig(
        account_id="channel-2",
        channel_type="signal",
        display_name="Signal",
        credential_refs={"password": "$credential:bot.token"},
        agent_id="agent-user",
        user_email=ALICE,
        adapter_location="executor",
        executor_id="alice-laptop",
    )
    async with store.session_factory() as session:
        session.add(
            ExecutorRow(
                executor_id="alice-laptop",
                name="alice-laptop",
                owner_email=ALICE,
                executor_type="websocket",
            )
        )
        await session.commit()
    manager = ChannelManager(
        session_factory=store.session_factory,
        inbound_pipeline=None,  # type: ignore[arg-type]
        secrets_provider=store.secrets,
        artifact_store=None,
        event_bus=EventBus(),
        ws_provider=executors,
        credentials_provider=credentials,
    )
    try:
        await manager.start_account(config)
        sent = executors.connections["alice-laptop"].sent
        # Another person's credential of the same name is never sent.
        assert [call["credentials"].get("password") for call in sent][:1] == (
            [OWN_VALUE] if started else [None]
        )
    finally:
        await manager.stop_all()


async def test_a_grant_goes_when_only_a_system_secret_is_left(store: Store) -> None:
    await store.secrets.set_secret(NAME, OWN_VALUE, ALICE)

    async with store.session_factory() as session, session.begin():
        await session.execute(delete(Secret).where(Secret.user_email == ALICE, Secret.name == NAME))
        changed = await remove_secret_grants(session, owner_email=ALICE, name=NAME)

    async with store.session_factory() as session:
        permissions = await session.scalar(
            select(Agent.permissions).where(Agent.agent_id == "agent-user")
        )
    assert changed == 1
    assert NAME not in (permissions or {}).get("allowed_secrets", [])
