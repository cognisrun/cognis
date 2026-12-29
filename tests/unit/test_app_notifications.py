"""App health in dashboard notifications, through the real routes and package service."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI, Request, Response
from starlette.middleware.base import RequestResponseEndpoint

from cognis.api.authentication import AuthenticatedUser
from cognis.api.routes.dashboard import router
from cognis.core.artifact_sharing import manage_document_shares
from cognis.core.schedule_management import delete_user_schedule
from cognis.core.user_preferences import UserPreferencesService
from cognis.store.models import Schedule, Task
from cognis.store.queries import create_schedule
from tests.unit.package_env import (
    ATLAS,
    BROOK,
    OTHER,
    OWNER,
    PackageEnv,
    as_before_apps_owned_their_resources,
    package_env,
)
from tests.unit.test_journal_package import NEW_CONFIG, ledger_of, make_service, plan

pytestmark = pytest.mark.asyncio

# sha256 of the sorted "code:resource_key" pairs, first 32 hex digits (computed by hand).
COLLECT_MISSING = "4fd95fd2b0080cf050f86e37f47f2d40"
COLLECT_AND_BROOK_GRANT_MISSING = "3c2d5797fa91f4befa7e76b9f53ca10c"


@asynccontextmanager
async def dashboard_client(env: PackageEnv, email: str) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(router)
    app.state.session_factory = env.factory
    # Dashboard notices a person dismissed live in their preferences.
    app.state.user_preferences = UserPreferencesService(env.factory, None)

    @app.middleware("http")
    async def authenticate(request: Request, call_next: RequestResponseEndpoint) -> Response:
        request.state.user = AuthenticatedUser(email, "user")
        return await call_next(request)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        yield client


async def issues(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    response = await client.get("/api/v1/dashboard/issues")
    assert response.status_code == 200
    return list(response.json()["issues"])


async def dismiss(client: httpx.AsyncClient, configuration: str, token: str) -> httpx.Response:
    return await client.post(
        f"/api/v1/dashboard/issues/apps/{configuration}/dismiss", json={"incident_token": token}
    )


async def configured(env: PackageEnv) -> tuple[str, dict[str, str]]:
    service = await make_service(env)
    planned = await plan(service, action="configure", config=NEW_CONFIG)
    result = await service.apply_plan(OWNER, planned.plan_id, planned.plan_hash)
    assert result.status == "applied" and result.configuration_id is not None
    return result.configuration_id, await ledger_of(env, result.configuration_id)


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_an_unhealthy_app_is_one_notification_that_can_be_dismissed(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        configuration, ledger = await configured(env)
        async with dashboard_client(env, OWNER) as client:
            assert await issues(client) == []

            with as_before_apps_owned_their_resources():
                await delete_user_schedule(
                    session_factory=env.factory,
                    scheduler=None,
                    notification_service=None,
                    owner_email=OWNER,
                    schedule_id=ledger["schedule.collect"],
                )
            # A failed schedule the app manages is folded into it; an unmanaged one is not.
            async with env.factory() as db:
                unmanaged = await create_schedule(
                    db,
                    name="Unrelated",
                    cron_expr="0 8 * * *",
                    agent_id=ATLAS,
                    task_template={},
                    created_by=OWNER,
                )
                await db.execute(
                    sa.update(Schedule)
                    .where(
                        Schedule.schedule_id.in_(
                            [ledger["schedule.handler[atlas]"], unmanaged.schedule_id]
                        )
                    )
                    .values(
                        # Direct delivery: the person, not the agent, handles the failure.
                        last_run_status="failed",
                        consecutive_errors=3,
                        completion_mode_family="direct",
                    )
                )
                await db.commit()

            found = {item["resource"]["type"]: item for item in await issues(client)}
            assert set(found) == {"app", "schedule"}
            assert found["schedule"]["resource"]["id"] == unmanaged.schedule_id
            app = found["app"]
            assert app["kind"] == "app_unhealthy"
            assert app["severity"] == "critical"
            assert app["title"] == "Journal"
            assert app["detail"] == "Something the app needs is missing"
            assert app["resource"] == {"type": "app", "id": configuration, "label": "Journal"}
            assert app["action_url"] == f"/apps/{configuration}"
            assert app["dismiss_token"] == COLLECT_MISSING

            assert (await dismiss(client, configuration, COLLECT_MISSING)).status_code == 200
            # With the app's issue gone, the failed schedule it manages shows up on its own.
            assert {
                (item["resource"]["type"], item["resource"]["id"]) for item in await issues(client)
            } == {
                ("schedule", unmanaged.schedule_id),
                ("schedule", ledger["schedule.handler[atlas]"]),
            }

            # A new issue brings the app back, under a new token.
            async with env.factory() as db:
                await manage_document_shares(
                    db,
                    owner_email=OWNER,
                    owner_agent_id=None,
                    content_ref=ledger["journal"],
                    action="revoke",
                    agent_id=BROOK,
                    permission="read",
                )
                await db.commit()
            found = {item["resource"]["type"]: item for item in await issues(client)}
            assert found["app"]["detail"] == "Something the app needs is missing and 1 more"
            assert found["app"]["dismiss_token"] == COLLECT_AND_BROOK_GRANT_MISSING

            # The old token no longer names the incident.
            stale = await dismiss(client, configuration, COLLECT_MISSING)
            assert stale.status_code == 409
            assert stale.json()["detail"]["code"] == "stale_incident"
            assert "app" in {item["resource"]["type"] for item in await issues(client)}


async def test_a_schedule_failure_the_app_does_not_report_is_still_shown(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        _, ledger = await configured(env)
        # The schedule failed before it made a task, so the app's health has nothing to say.
        async with env.factory() as db:
            await db.execute(
                sa.update(Schedule)
                .where(Schedule.schedule_id == ledger["schedule.collect"])
                .values(
                    # Direct delivery: the person, not the agent, handles the failure.
                    last_run_status="failed",
                    consecutive_errors=3,
                    completion_mode_family="direct",
                )
            )
            await db.commit()

        async with dashboard_client(env, OWNER) as client:
            found = await issues(client)

        assert [(item["resource"]["type"], item["resource"]["id"]) for item in found] == [
            ("schedule", ledger["schedule.collect"])
        ]


async def test_a_schedule_failure_shows_while_an_unrelated_app_finding_is_dismissed(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        configuration, ledger = await configured(env)
        async with env.factory() as db:
            await manage_document_shares(
                db,
                owner_email=OWNER,
                owner_agent_id=None,
                content_ref=ledger["journal"],
                action="revoke",
                agent_id=BROOK,
                permission="read",
            )
            await db.commit()
        async with dashboard_client(env, OWNER) as client:
            (app,) = await issues(client)
            assert app["detail"] == "Something the app needs is missing"
            assert (await dismiss(client, configuration, app["dismiss_token"])).status_code == 200
            assert await issues(client) == []

            # The schedule fails before it makes a task, so the app's health has nothing new.
            async with env.factory() as db:
                await db.execute(
                    sa.update(Schedule)
                    .where(Schedule.schedule_id == ledger["schedule.collect"])
                    .values(
                        # Direct delivery: the person, not the agent, handles the failure.
                        last_run_status="failed",
                        consecutive_errors=3,
                        completion_mode_family="direct",
                    )
                )
                await db.commit()
            found = await issues(client)

        assert [(item["resource"]["type"], item["resource"]["id"]) for item in found] == [
            ("schedule", ledger["schedule.collect"])
        ]


async def test_only_the_owner_sees_and_dismisses_an_apps_issue(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        configuration, ledger = await configured(env)
        with as_before_apps_owned_their_resources():
            await delete_user_schedule(
                session_factory=env.factory,
                scheduler=None,
                notification_service=None,
                owner_email=OWNER,
                schedule_id=ledger["schedule.collect"],
            )
        async with dashboard_client(env, OTHER) as client:
            assert await issues(client) == []
            assert (await dismiss(client, configuration, COLLECT_MISSING)).status_code == 404
        async with dashboard_client(env, OWNER) as client:
            assert len(await issues(client)) == 1


async def test_a_failed_run_repaired_by_another_trigger_leaves_no_notification(
    tmp_path: Path,
) -> None:
    async with package_env(tmp_path) as env:
        configuration, ledger = await configured(env)
        schedule_id = ledger["schedule.collect"]
        now = datetime.now(UTC)

        async def run(status: str, source_type: str, age: int, source_ref: str | None) -> str:
            task_id = f"task_{uuid.uuid4().hex}"
            async with env.factory() as db:
                db.add(
                    Task(
                        task_id=task_id,
                        title="Run",
                        status=status,
                        created_by=OWNER,
                        agent_id=ATLAS,
                        source_type=source_type,
                        source_ref=source_ref,
                        workflow_id="wf_sweep",
                        result_data={"vars": {"mode": "full"}},
                        created_at=now - timedelta(hours=age),
                        updated_at=now - timedelta(hours=age),
                    )
                )
                await db.commit()
            return task_id

        failed = await run("failed", "scheduler", 5, schedule_id)
        async with env.factory() as db:
            await db.execute(
                sa.update(Schedule)
                .where(Schedule.schedule_id == schedule_id)
                .values(
                    last_run_status="failed",
                    last_terminal_task_id=failed,
                    completion_mode_family="direct",
                )
            )
            await db.commit()
        async with dashboard_client(env, OWNER) as client:
            (app,) = await issues(client)
            assert app["resource"]["id"] == configuration
            assert app["detail"] == "Scheduled run failed"

            # The board's own action ran the same sweep fine; the schedule still says failed.
            await run("completed", "deliverable_action", 1, None)

            assert await issues(client) == []
