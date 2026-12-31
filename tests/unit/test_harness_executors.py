"""Negotiation, reported state and eligibility of executors that host harness sessions."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from fastapi import HTTPException

from cognis.api.models import LLMProviderRequest
from cognis.core.executor_management import list_executors_route
from cognis.core.harness_executors import (
    harness_host_refusal,
    harness_host_report,
    harness_status,
)
from cognis.core.management_access import ManagementActor
from cognis.core.provider_management import ProviderManagement
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.llm.harness_check import selected_executors
from cognis.providers.llm.harness_contracts import HarnessKind
from cognis.providers.llm.inference_router import InferenceRouter
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import Base, ExecutorRow, User
from tests.unit.harness_env import (
    EXECUTOR,
    Controller,
    ScriptedExecutor,
    add_executor,
    executor_row,
    inference_metadata,
    runtime_status,
    until,
)

CLAUDE = HarnessKind.CLAUDE_CODE
ALICE, BOB = "alice@example.com", "bob@example.com"


@pytest_asyncio.fixture
async def session_factory(tmp_path: Path) -> AsyncIterator[Any]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'cognis.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield create_session_factory(engine)
    await engine.dispose()


@pytest_asyncio.fixture
async def controllers(session_factory: Any) -> AsyncIterator[tuple[Controller, Controller]]:
    pair = Controller(session_factory, "controller-a"), Controller(session_factory, "controller-b")
    yield pair
    for controller in pair:
        await controller.close()


async def _status(session_factory: Any) -> Any:
    return harness_status((await executor_row(session_factory)).runtime_metadata, CLAUDE)


@pytest.mark.asyncio
async def test_connected_executor_is_a_target_on_every_controller(
    session_factory: Any, controllers: tuple[Controller, Controller]
) -> None:
    owner, other = controllers
    await add_executor(session_factory, labels={"zone": "lab"})
    await owner.connect(ScriptedExecutor(runtimes={"claude_code": runtime_status("ready")}))

    row = await executor_row(session_factory)
    assert row.runtime_metadata["capabilities"]["harness_v1"] is True
    assert (await _status(session_factory)).version == "2.1.0"
    for controller in (owner, other):
        router = InferenceRouter(controller.websocket, session_factory=session_factory)
        targets = await router.harness_targets(
            CLAUDE, executor_id=None, executor_labels={"zone": "lab"}, provider_owner=ALICE
        )
        assert [handle.executor_id for _, handle in targets] == [EXECUTOR]
        assert (
            await router.harness_targets(
                CLAUDE, executor_id=None, executor_labels={"zone": "office"}, provider_owner=ALICE
            )
            == []
        )
        # The executor never reported Codex.
        assert (
            await router.harness_targets(
                HarnessKind.CODEX, executor_id=EXECUTOR, executor_labels=None, provider_owner=ALICE
            )
            == []
        )


@pytest.mark.asyncio
async def test_heartbeat_updates_the_stored_status(
    session_factory: Any, controllers: tuple[Controller, Controller]
) -> None:
    owner, other = controllers
    await add_executor(session_factory)
    executor = await owner.connect(ScriptedExecutor())
    assert (await _status(session_factory)).state == "absent"

    executor.heartbeat(
        {
            "claude_code": {**runtime_status("installing"), "path": "/home/alice/claude"},
            "unknown": runtime_status("ready"),
        }
    )

    async def installing() -> bool:
        return (await _status(session_factory)).state == "installing"

    await until(installing)
    stored = (await executor_row(session_factory)).runtime_metadata["harness_runtimes"]
    assert stored == {"claude_code": runtime_status("installing")}
    await other.websocket.refresh_cluster_directory()
    seen = other.websocket.get_handle(EXECUTOR).metadata["runtime_metadata"]
    assert harness_status(seen, CLAUDE).state == "installing"


@pytest.mark.asyncio
async def test_executor_that_lost_the_protocol_stops_being_a_target(
    session_factory: Any, controllers: tuple[Controller, Controller]
) -> None:
    owner, _ = controllers
    await add_executor(session_factory)
    first = await owner.connect(ScriptedExecutor())
    first.disconnect()
    await until(lambda: owner.websocket.get_ready_connection(EXECUTOR) is None)

    await owner.connect(ScriptedExecutor(harness=False))

    row = await executor_row(session_factory)
    assert row.runtime_metadata["capabilities"]["harness_v1"] is False
    assert await _status(session_factory) is None
    assert harness_host_refusal(row, provider_owner=ALICE) == "protocol_unsupported"


async def _row(session_factory: Any, **changes: Any) -> Any:
    """An executor that may host sessions, with ``changes`` applied."""

    row = await add_executor(session_factory)
    capabilities = {"harness_v1": True, "local_inference": True, "inference": True, "tools": []}
    capabilities |= changes.pop("capabilities", {})
    row.runtime_state = "active"
    row.desired_config_version = row.applied_config_version = 1
    row.runtime_metadata = {
        **inference_metadata(row.config),
        "capabilities": capabilities,
        "harness_runtimes": {"claude_code": runtime_status("ready")},
    } | changes.pop("metadata", {})
    for name, value in changes.items():
        setattr(row, name, value)
    return row


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({}, None),
        ({"status": "inactive"}, "executor_inactive"),
        ({"runtime_state": "offline"}, "executor_offline"),
        ({"runtime_state": "stale"}, "executor_offline"),
        ({"capabilities": {"harness_v1": False}}, "protocol_unsupported"),
        # Local inference is for local models. Only an executor that did not announce
        # that it hosts sessions without it needs it on.
        (
            {
                "config": {"local_inference_enabled": False},
                "capabilities": {
                    "harness_without_local_inference": True,
                    "local_inference": False,
                    "inference": False,
                },
            },
            None,
        ),
        ({"config": {"local_inference_enabled": False}}, "local_inference_disabled"),
        ({"capabilities": {"local_inference": False}}, "local_inference_unavailable"),
        ({"enabled_tools": ["read"]}, None),
        ({"enabled_tool_groups": ["shell"]}, None),
        ({"capabilities": {"tools": ["read"]}}, None),
        ({"config": {"local_inference_enabled": True, "mcp_server_ids": ["weather"]}}, None),
        ({"runtime_state": "blocked"}, "configuration_failed"),
        ({"runtime_state": "reconfiguring"}, "configuration_pending"),
        ({"desired_config_version": 2}, "configuration_pending"),
        ({"metadata": {"harness_runtimes": {}}}, "harness_unsupported"),
    ],
)
async def test_each_refusal_reason(
    session_factory: Any, changes: dict[str, Any], reason: str | None
) -> None:
    row = await _row(session_factory, **changes)
    assert harness_host_refusal(row, provider_owner=ALICE, harness=CLAUDE) == reason


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("executor_owner", "provider_owner", "reason"),
    [
        (SYSTEM_USER_EMAIL, ALICE, None),
        (SYSTEM_USER_EMAIL, SYSTEM_USER_EMAIL, None),
        (ALICE, ALICE, None),
        (ALICE, SYSTEM_USER_EMAIL, "executor_not_shared"),
        (ALICE, BOB, "executor_not_available"),
    ],
)
async def test_who_may_use_a_private_executor(
    session_factory: Any, executor_owner: str, provider_owner: str, reason: str | None
) -> None:
    row = await _row(session_factory, owner_email=executor_owner)
    assert harness_host_refusal(row, provider_owner=provider_owner, harness=CLAUDE) == reason


@pytest.mark.asyncio
async def test_another_users_private_executor_tells_nothing(session_factory: Any) -> None:
    # Offline as well, which a report to its owner would say.
    row = await _row(session_factory, owner_email=ALICE, runtime_state="offline")
    report = harness_host_report(row, CLAUDE, provider_owner=BOB)
    assert (report.code, report.state, report.version, report.can_retry) == (
        "executor_not_available",
        "unusable",
        None,
        False,
    )
    assert report.message == "This executor is not available to this provider."


@pytest.mark.asyncio
async def test_labels_select_only_shared_and_own_executors(
    session_factory: Any, controllers: tuple[Controller, Controller]
) -> None:
    controller, _ = controllers
    async with session_factory() as session:
        session.add_all(User(email=email, name=email, password_hash="h") for email in (ALICE, BOB))
        await session.commit()
    for executor_id, owner in (("shared", SYSTEM_USER_EMAIL), ("alices", ALICE), ("bobs", BOB)):
        await add_executor(session_factory, executor_id, owner_email=owner)
        await controller.connect(ScriptedExecutor(executor_id))
    router = InferenceRouter(controller.websocket, session_factory=session_factory)

    for owner, expected in ((ALICE, ["alices", "shared"]), (SYSTEM_USER_EMAIL, ["shared"])):
        targets = await router.harness_targets(
            CLAUDE, executor_id=None, executor_labels={}, provider_owner=owner
        )
        assert sorted(handle.executor_id for _, handle in targets) == expected
        selected = await selected_executors(
            session_factory, CLAUDE, {"executor_labels": {}}, provider_owner=owner
        )
        assert [row.executor_id for row, _ in selected] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("announces", "reason"), [(True, None), (False, "local_inference_disabled")]
)
async def test_ready_decides_whether_local_inference_is_needed(
    session_factory: Any,
    controllers: tuple[Controller, Controller],
    announces: bool,
    reason: str | None,
) -> None:
    owner, _ = controllers
    await add_executor(session_factory, config={"local_inference_enabled": False})
    await owner.connect(ScriptedExecutor(without_local_inference=announces))

    row = await executor_row(session_factory)
    assert harness_host_refusal(row, provider_owner=ALICE) == reason


@pytest.mark.asyncio
@pytest.mark.parametrize("announces", [True, False])
async def test_provider_selectors_need_local_inference_only_where_the_executor_does(
    session_factory: Any, announces: bool
) -> None:
    async with session_factory() as session:
        session.add(User(email=ALICE, name=ALICE, password_hash="h"))
        await session.commit()
    await add_executor(
        session_factory,
        "alices",
        owner_email=ALICE,
        labels={"zone": "lab"},
        config={"local_inference_enabled": False},
    )
    async with session_factory() as session:
        row = await session.get(ExecutorRow, "alices")
        row.runtime_metadata = {"capabilities": {"harness_without_local_inference": announces}}
        await session.commit()
    service = ProviderManagement(session_factory, SimpleNamespace())
    actor = ManagementActor(ALICE, "user")
    harness = {
        "preset": "claude_code",
        "credential_kind": "subscription_token",
        "auth_config": {"mode": "secret", "secret_name": "claude-token"},
    }

    def request(provider_id: str, config: dict[str, Any]) -> LLMProviderRequest:
        return LLMProviderRequest(
            provider_id=provider_id,
            display_name=provider_id,
            location="executor",
            config=config,
        )

    for provider_id, selector in (
        ("by-id", {"executor_id": "alices"}),
        ("by-label", {"executor_labels": {"zone": "lab"}}),
    ):
        if announces:
            await service.create(actor, request(provider_id, {**harness, **selector}))
        else:
            with pytest.raises(HTTPException) as unusable:
                await service.create(actor, request(provider_id, {**harness, **selector}))
            assert unusable.value.status_code == 400
        with pytest.raises(HTTPException) as refused:
            await service.create(
                actor, request(f"local-{provider_id}", {"preset": "ollama", **selector})
            )
        assert refused.value.status_code == 400


@pytest.mark.asyncio
async def test_only_the_owner_can_select_and_see_a_private_executor(session_factory: Any) -> None:
    async with session_factory() as session:
        session.add_all(User(email=email, name=email, password_hash="h") for email in (ALICE, BOB))
        await session.commit()
    await add_executor(session_factory, "alices", owner_email=ALICE)
    service = ProviderManagement(session_factory, SimpleNamespace())

    def request(provider_id: str, **config: Any) -> LLMProviderRequest:
        return LLMProviderRequest(
            provider_id=provider_id,
            display_name=provider_id,
            location="executor",
            config={
                "preset": "claude_code",
                "credential_kind": "subscription_token",
                "auth_config": {"mode": "secret", "secret_name": "claude-token"},
                "executor_id": "alices",
                **config,
            },
        )

    await service.create(ManagementActor(ALICE, "user"), request("own"))
    for actor, payload in (
        (ManagementActor(BOB, "admin"), request("others")),
        (ManagementActor(ALICE, "admin"), request("everyones", scope="system")),
    ):
        with pytest.raises(HTTPException) as refused:
            await service.create(actor, payload)
        assert refused.value.status_code == 400
    deps = SimpleNamespace(session_factory=session_factory)
    for email, visible in ((ALICE, ["alices"]), (BOB, [])):
        rows = await list_executors_route(deps, ManagementActor(email, "admin"))
        assert [row.executor_id for row in rows] == visible
