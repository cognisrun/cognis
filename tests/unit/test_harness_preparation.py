"""When executors are asked to install a harness, and the connection test of such a provider."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from cognis.api.models import LLMProviderRequest, LLMProviderUpdateRequest
from cognis.core.harness_executors import harness_host_report
from cognis.core.harness_preparation import HarnessPreparation
from cognis.core.management_access import ManagementActor
from cognis.core.provider_management import ProviderManagement
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.executor.forwarding import ForwardedExecutorConnection
from cognis.providers.llm.harness_contracts import HarnessKind
from cognis.providers.llm.inference_router import InferenceRouter
from cognis.providers.llm.litellm import LiteLLMProvider, _oauth_token_secret_name
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import Base, LLMProvider, User
from tests.unit.harness_env import (
    EXECUTOR,
    Controller,
    ScriptedExecutor,
    add_executor,
    add_provider,
    executor_row,
    runtime_status,
    until,
)

ADMIN = ManagementActor("alice@example.com", "admin")
PREPARE = "harness.prepare"


@pytest_asyncio.fixture(params=["sqlite", "postgresql"])
async def session_factory(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Any]:
    if request.param == "sqlite":
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'cognis.db'}")
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield create_session_factory(engine)
        await engine.dispose()
        return
    url = os.getenv("COGNIS_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
    url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    schema = f"harness_preparation_{uuid.uuid4().hex[:12]}"
    admin = create_async_engine(url)
    async with admin.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": schema, "timezone": "UTC"}}
    )
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield create_session_factory(engine)
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await admin.dispose()


@pytest_asyncio.fixture
async def controllers(session_factory: Any) -> AsyncIterator[tuple[Controller, Controller]]:
    pair = Controller(session_factory, "controller-a"), Controller(session_factory, "controller-b")
    yield pair
    for controller in pair:
        await controller.close()


def _providers(controller: Controller) -> ProviderManagement:
    return ProviderManagement(
        controller.session_factory,
        SimpleNamespace(invalidate_provider=lambda _provider_id: None),
        harness_preparation=controller.preparation,
    )


async def _report(session_factory: Any) -> Any:
    return harness_host_report(
        await executor_row(session_factory),
        HarnessKind.CLAUDE_CODE,
        provider_owner=SYSTEM_USER_EMAIL,
    )


async def _quiet() -> None:
    """Give a call that must not happen the time to happen."""

    await asyncio.sleep(0.2)


@pytest.mark.asyncio
async def test_enabling_and_reselecting_prepares_exactly_the_selected_executors(
    session_factory: Any, controllers: tuple[Controller, Controller]
) -> None:
    controller, _ = controllers
    executors = {}
    for executor_id, zone in (("exec-1", "lab"), ("exec-2", "lab"), ("exec-3", "office")):
        await add_executor(session_factory, executor_id, labels={"zone": zone})
        executors[executor_id] = await controller.connect(ScriptedExecutor(executor_id))
    service = _providers(controller)
    config = {
        "preset": "claude_code",
        "credential_kind": "subscription_token",
        "auth_config": {"mode": "secret", "secret_name": "claude-token"},
    }
    await service.create(
        ADMIN,
        LLMProviderRequest(
            provider_id="claude",
            display_name="Claude Code",
            location="executor",
            status="disabled",
            config={**config, "executor_labels": {"zone": "lab"}},
        ),
    )
    await _quiet()
    assert [executor.count(PREPARE) for executor in executors.values()] == [0, 0, 0]

    # The save returns although the installation has not even been accepted.
    release = asyncio.Event()

    async def slow(_params: Any) -> dict[str, Any]:
        await release.wait()
        return runtime_status("ready")

    executors["exec-1"].prepare = executors["exec-2"].prepare = slow
    async with asyncio.timeout(2):
        await service.update(ADMIN, "claude", LLMProviderUpdateRequest(status="active"))
    await until(lambda: executors["exec-1"].count(PREPARE) and executors["exec-2"].count(PREPARE))
    release.set()
    await _quiet()
    assert [executor.count(PREPARE) for executor in executors.values()] == [1, 1, 0]

    await service.update(
        ADMIN, "claude", LLMProviderUpdateRequest(config={**config, "executor_id": "exec-3"})
    )
    await until(lambda: executors["exec-3"].count(PREPARE))
    await _quiet()
    assert [executor.count(PREPARE) for executor in executors.values()] == [1, 1, 1]


@pytest.mark.asyncio
async def test_executor_deselected_meanwhile_is_not_prepared(
    session_factory: Any, controllers: tuple[Controller, Controller]
) -> None:
    controller, _ = controllers
    await add_executor(session_factory)
    await add_provider(session_factory)
    executor = ScriptedExecutor()
    await controller.connect(executor)
    # The connection is prepared once by itself; only later calls count below.
    await until(lambda: executor.count(PREPARE))
    executor.calls.clear()
    router = InferenceRouter(controller.websocket, session_factory=session_factory)

    class DisabledMeanwhile:
        async def harness_targets(self, *args: Any, **selector: Any) -> Any:
            targets = await router.harness_targets(*args, **selector)
            assert targets
            async with session_factory() as session:
                (await session.get(LLMProvider, "claude")).status = "disabled"
                await session.commit()
            return targets

    preparation = HarnessPreparation(session_factory, DisabledMeanwhile())  # type: ignore[arg-type]
    assert await preparation.prepare_provider("claude") == []
    assert PREPARE not in [method for method, _ in executor.calls]


@pytest.mark.asyncio
async def test_connecting_executor_is_prepared_only_for_providers_that_select_it(
    session_factory: Any, controllers: tuple[Controller, Controller]
) -> None:
    controller, _ = controllers
    await add_executor(session_factory)
    await add_executor(session_factory, "exec-2")
    await add_executor(session_factory, "exec-old")
    await add_provider(session_factory)
    await add_provider(session_factory, "also-exec-1")
    await add_provider(session_factory, "off", status="disabled", executor_id="exec-2")
    await add_provider(session_factory, "plain", preset="openai", executor_id="exec-2")
    await add_provider(session_factory, "old", executor_id="exec-old")

    selected = await controller.connect(ScriptedExecutor())
    other = await controller.connect(ScriptedExecutor("exec-2"))
    old = await controller.connect(ScriptedExecutor("exec-old", harness=False))

    await until(lambda: selected.count(PREPARE))
    await _quiet()
    # Two providers need the same installation.
    assert selected.count(PREPARE) == 1
    assert other.count(PREPARE) == old.count(PREPARE) == 0
    assert (await _report(session_factory)).state == "ready"


@pytest.mark.asyncio
async def test_executor_with_agent_tools_and_mcp_servers_is_prepared(
    session_factory: Any, controllers: tuple[Controller, Controller]
) -> None:
    controller, _ = controllers
    await add_executor(
        session_factory,
        enabled_tools=["*"],
        config={"local_inference_enabled": True, "mcp_server_ids": ["weather"]},
    )
    await add_provider(session_factory)
    executor = await controller.connect(ScriptedExecutor())

    await until(lambda: executor.count(PREPARE))

    async def ready() -> bool:
        return (await _report(session_factory)).state == "ready"

    await until(ready)


@pytest.mark.asyncio
async def test_only_the_owners_private_executor_is_prepared(
    session_factory: Any, controllers: tuple[Controller, Controller]
) -> None:
    controller, _ = controllers
    async with session_factory() as session:
        session.add_all(
            User(email=email, name=email, password_hash="h")
            for email in (ADMIN.email, "bob@example.com")
        )
        await session.commit()
    await add_executor(session_factory, owner_email=ADMIN.email, labels={"zone": "lab"})
    await add_executor(
        session_factory, "exec-2", owner_email="bob@example.com", labels={"zone": "lab"}
    )
    own = await controller.connect(ScriptedExecutor())
    other = await controller.connect(ScriptedExecutor("exec-2"))
    await add_provider(session_factory)
    service = _providers(controller)
    # The shared provider reaches neither of them.
    assert await controller.preparation.prepare_provider("claude") == []

    await service.update(
        ADMIN,
        "claude",
        LLMProviderUpdateRequest(
            owner_scope="user",
            config={
                "preset": "claude_code",
                "credential_kind": "subscription_token",
                "auth_config": {"mode": "secret", "secret_name": "claude-token"},
                "executor_labels": {"zone": "lab"},
            },
        ),
    )

    await until(lambda: own.count(PREPARE))
    await _quiet()
    assert other.count(PREPARE) == 0


@pytest.mark.asyncio
async def test_provider_saved_on_one_controller_prepares_an_executor_of_another(
    session_factory: Any,
    controllers: tuple[Controller, Controller],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, other = controllers
    await add_executor(session_factory)
    executor = await owner.connect(ScriptedExecutor(runtimes={"claude_code": runtime_status()}))
    await add_provider(session_factory)

    async def bridge(
        self: ForwardedExecutorConnection, method: str, params: Any, **options: Any
    ) -> Any:
        connection = owner.websocket.get_ready_connection(self.executor_id)
        return await connection.rpc_call(method, params, **options)

    monkeypatch.setattr(ForwardedExecutorConnection, "rpc_call", bridge)
    # Both see the same change at once; the executor treats the repeated request as done.
    prepared = await asyncio.gather(
        owner.preparation.prepare_provider("claude"), other.preparation.prepare_provider("claude")
    )
    assert prepared == [[EXECUTOR], [EXECUTOR]]

    async def ready() -> bool:
        return (await _report(session_factory)).state == "ready"

    await until(ready)
    assert all(params == {"harness": "claude_code"} for m, params in executor.calls if m == PREPARE)


@pytest.mark.asyncio
async def test_failed_installation_is_visible_and_can_be_repeated(
    session_factory: Any, controllers: tuple[Controller, Controller]
) -> None:
    controller, _ = controllers
    await add_executor(session_factory)
    await add_provider(session_factory)
    executor = ScriptedExecutor()
    executor.prepare = lambda _params: runtime_status("failed", error_code="download_failed")
    await controller.connect(executor)

    async def state(expected: str) -> bool:
        return (await _report(session_factory)).state == expected

    await until(lambda: state("install_failed"))
    report = await _report(session_factory)
    assert report.can_retry
    assert report.code == "download_failed"
    assert "internet access" in report.message
    revision = (await executor_row(session_factory)).runtime_metadata["monitor_runtime_revision"]
    await _quiet()
    assert executor.count(PREPARE) == 1

    executor.prepare = lambda _params: runtime_status("ready")
    assert await controller.preparation.prepare_provider("claude") == [EXECUTOR]
    await until(lambda: state("ready"))
    # Open settings pages read the executor again when this changes.
    updated = (await executor_row(session_factory)).runtime_metadata["monitor_runtime_revision"]
    assert updated != revision


@pytest.mark.parametrize(
    ("terminal", "ok"),
    [
        ({"category": "invalid_request", "code": "harness_provider"}, True),
        ({"category": "other", "code": "harness_provider"}, False),
        ({"category": "connection", "code": "harness_provider"}, False),
        ({"category": "rate_limit", "code": "harness_capacity"}, False),
        ({"category": "other", "code": "harness_unavailable"}, False),
    ],
)
@pytest.mark.asyncio
async def test_connection_test_starts_a_session_without_a_provider_request(
    session_factory: Any,
    controllers: tuple[Controller, Controller],
    monkeypatch: pytest.MonkeyPatch,
    terminal: dict[str, Any],
    ok: bool,
) -> None:
    controller, _ = controllers
    monkeypatch.setenv("CLAUDE_TEST_TOKEN", "synthetic-token")
    await add_executor(session_factory)
    await add_provider(session_factory, auth_config={"mode": "env", "env_var": "CLAUDE_TEST_TOKEN"})
    llm = LiteLLMProvider(
        session_factory,
        SimpleNamespace(),
        inference_router=InferenceRouter(controller.websocket, session_factory=session_factory),
    )
    offline = await llm.test_provider("claude")
    assert (offline["ok"], offline["error_type"]) == (False, "executor_unavailable")
    assert "not connected" in offline["error_detail"]

    executor = ScriptedExecutor(runtimes={"claude_code": runtime_status("ready")})
    executor.inference_result = {
        "error": "No messages to compact",
        "response_error": {**terminal, "message": "No messages to compact"},
    }
    await controller.connect(executor)
    result = await llm.test_provider("claude")

    assert result["ok"] is ok
    assert result["executor_id"] == EXECUTOR
    assert result["model_called"] is False
    assert ("not called" in result["message"]) if ok else result["error_detail"]
    request = next(params for method, params in executor.calls if method == "llm.complete")
    exchange = request["request_kwargs"]["harness"]
    assert exchange["ephemeral"] and exchange["compact"] and exchange["delta"] == []
    # A harness that asked anyway would reach nobody.
    assert exchange["config"]["base_url"] == "http://127.0.0.1:1"
    assert exchange["credential"] == {"kind": "subscription_token", "api_key": "synthetic-token"}


@pytest.mark.asyncio
async def test_codex_subscription_uses_the_sign_in_that_cognis_keeps(
    session_factory: Any, controllers: tuple[Controller, Controller]
) -> None:
    controller, _ = controllers
    await add_executor(session_factory)
    await add_provider(
        session_factory, preset="codex_cli", auth_config={"mode": "oauth", "provider": "chatgpt"}
    )
    stored: dict[str, str] = {}

    class Secrets:
        async def get_secret(self, name: str, _owner: str, _agent: str | None) -> str:
            return stored[name]

    llm = LiteLLMProvider(
        session_factory,
        Secrets(),
        inference_router=InferenceRouter(controller.websocket, session_factory=session_factory),
    )
    executor = ScriptedExecutor(runtimes={"codex_cli": runtime_status("ready")})
    executor.inference_result = {
        "error": "Nothing to compact",
        "response_error": {"category": "invalid_request", "code": "harness_provider"},
    }
    await controller.connect(executor)
    assert (await llm.test_provider("claude"))["error_type"] == "authentication"

    async with session_factory() as session:
        name = _oauth_token_secret_name(await session.get(LLMProvider, "claude"))
    stored[name] = json.dumps(
        {"access_token": "chatgpt-access", "refresh_token": "r", "expires_at": 4102444800}
    )
    assert (await llm.test_provider("claude"))["ok"]
    request = next(params for method, params in executor.calls if method == "llm.complete")
    exchange = request["request_kwargs"]["harness"]
    assert exchange["harness"] == "codex_cli"
    assert exchange["credential"] == {"kind": "subscription_token", "api_key": "chatgpt-access"}


@pytest.mark.asyncio
async def test_connection_test_names_a_missing_credential(
    session_factory: Any, controllers: tuple[Controller, Controller]
) -> None:
    controller, _ = controllers
    await add_executor(session_factory)
    await add_provider(session_factory, auth_config={"mode": "env", "env_var": "NOT_SET_ANYWHERE"})
    llm = LiteLLMProvider(
        session_factory,
        SimpleNamespace(),
        inference_router=InferenceRouter(controller.websocket, session_factory=session_factory),
    )
    assert (await llm.test_provider("claude"))["error_type"] == "authentication"
    async with session_factory() as session:
        assert await session.get(LLMProvider, "claude") is not None
