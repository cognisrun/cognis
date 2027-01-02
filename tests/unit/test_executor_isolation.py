"""Executor isolation: detection on the executor and the controller snapshot."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from cognis.api.models import ExecutorCreateRequest, ExecutorUpdateRequest
from cognis.bootstrap import run_schema_bootstrap
from cognis.core.executor_management import (
    ExecutorManagementDependencies,
    create_executor_route,
    update_executor_route,
)
from cognis.core.management_access import ManagementActor
from cognis.core.runtime import environment_from_metadata
from cognis.executor.isolation import detect_isolation
from cognis.models.executor_isolation import configured_isolation
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import ExecutorRow
from cognis.store.queries import create_user


def _root(tmp_path: Path, *, files: dict[str, str] | None = None) -> Path:
    for relative, content in (files or {}).items():
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    ("environ", "files", "expected"),
    [
        ({"KUBERNETES_SERVICE_HOST": "10.0.0.1"}, {}, "kubernetes_pod"),
        ({}, {".dockerenv": ""}, "container"),
        ({}, {"run/.containerenv": ""}, "container"),
        ({}, {"proc/1/cgroup": "0::/system.slice/docker-abc.scope\n"}, "container"),
        ({}, {"proc/1/cgroup": "0::/init.scope\n"}, "host"),
        # Nothing to read: a guess could make a laptop look isolated.
        ({}, {}, "unknown"),
    ],
)
def test_detects_where_the_executor_runs(tmp_path, environ, files, expected):
    assert detect_isolation(environ, _root(tmp_path, files=files)) == expected


def test_administrator_override_wins(tmp_path):
    root = _root(tmp_path, files={".dockerenv": ""})
    assert detect_isolation({"COGNIS_EXECUTOR_ISOLATION": "host"}, root) == "host"
    assert (
        detect_isolation({"COGNIS_EXECUTOR_ISOLATION": "kubernetes_pod"}, _root(tmp_path / "plain"))
        == "kubernetes_pod"
    )


def test_unknown_override_reports_unknown(tmp_path):
    root = _root(tmp_path, files={".dockerenv": ""})
    assert detect_isolation({"COGNIS_EXECUTOR_ISOLATION": "sandboxed"}, root) == "unknown"


def test_a_self_report_is_telemetry_and_never_the_policy_value():
    snapshot = environment_from_metadata(
        {"environment": {"home": "/home/dev", "isolation": "kubernetes_pod"}}
    )
    assert snapshot.reported_isolation == "kubernetes_pod"
    assert snapshot.isolation == "unknown"


def test_the_policy_value_is_what_the_administrator_set():
    snapshot = environment_from_metadata(
        {"environment": {"home": "/home/dev", "isolation": "host"}},
        isolation=configured_isolation({"isolation": "container"}),
    )
    assert (snapshot.isolation, snapshot.reported_isolation) == ("container", "host")


@pytest.mark.parametrize("config", [None, {}, {"isolation": "vm"}, {"isolation": 1}])
def test_unset_or_unexpected_configuration_counts_as_unknown(config):
    assert configured_isolation(config) == "unknown"


@pytest.fixture
async def management(tmp_path: Path):
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/isolation.db")
    await run_schema_bootstrap(engine)
    factory = create_session_factory(engine)
    async with factory() as session:
        await create_user(
            session, email=SYSTEM_USER_EMAIL, name="System", role="admin", password_hash="h"
        )
        await create_user(session, email=ADMIN, name="Admin", role="admin", password_hash="h")
        await create_user(session, email=OWNER, name="Owner", password_hash="h")
        await session.commit()
    yield ExecutorManagementDependencies(
        session_factory=factory,
        websocket=SimpleNamespace(get_connection=lambda executor_id: None),
        fence=AsyncMock(),
        reconfigure=Mock(),
        trigger_reconcile=Mock(),
        sign_token=Mock(),
    )
    await engine.dispose()


ADMIN = "admin@example.com"
OWNER = "owner@example.com"


async def test_only_an_administrator_sets_the_isolation_of_an_executor(management):
    owner = ManagementActor(OWNER, "user")
    admin = ManagementActor(ADMIN, "admin")
    with pytest.raises(HTTPException) as refused:
        await create_executor_route(
            management,
            owner,
            ExecutorCreateRequest(
                name="Laptop", executor_type="websocket", config={"isolation": "kubernetes_pod"}
            ),
        )
    assert refused.value.status_code == 403
    created = await create_executor_route(
        management,
        owner,
        ExecutorCreateRequest(name="Laptop", executor_type="websocket", config={"theme": "plain"}),
    )
    executor_id = created.executor_id

    async def stored() -> dict:
        async with management.session_factory() as session:
            return dict((await session.get(ExecutorRow, executor_id)).config or {})

    with pytest.raises(HTTPException) as refused:
        await update_executor_route(
            management,
            owner,
            executor_id,
            ExecutorUpdateRequest(config={"theme": "plain", "isolation": "container"}),
        )
    assert refused.value.status_code == 403
    # The owner may still change everything else.
    await update_executor_route(
        management, owner, executor_id, ExecutorUpdateRequest(config={"theme": "dark"})
    )
    assert await stored() == {"theme": "dark"}

    pod = await create_executor_route(
        management,
        admin,
        ExecutorCreateRequest(
            name="Pod", executor_type="websocket", shared=True, config={"isolation": "container"}
        ),
    )
    await update_executor_route(
        management,
        admin,
        pod.executor_id,
        ExecutorUpdateRequest(config={"isolation": "kubernetes_pod"}),
    )
    async with management.session_factory() as session:
        assert (await session.get(ExecutorRow, pod.executor_id)).config == {
            "isolation": "kubernetes_pod"
        }
    with pytest.raises(HTTPException) as invalid:
        await update_executor_route(
            management, admin, pod.executor_id, ExecutorUpdateRequest(config={"isolation": "vm"})
        )
    assert invalid.value.status_code == 400


@pytest.mark.parametrize("environment", [{"home": "/home/dev"}, {"isolation": "vm"}])
def test_older_or_unexpected_executors_report_unknown(environment):
    assert environment_from_metadata({"environment": environment}).reported_isolation == "unknown"
