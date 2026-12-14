"""The packages API authenticates like other management routes and is owner-scoped."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI

from cognis.api.authentication import AuthenticatedUser
from cognis.api.routes.packages import router
from cognis.store.models import PackageConfigurationRow, PackagePlanRow, Schedule
from tests.unit.package_env import (
    ATLAS,
    BROOK,
    CEDAR,
    DUNE,
    OTHER,
    OWNER,
    VIEWER,
    PackageEnv,
    package_env,
)
from tests.unit.test_journal_package import NEW_CONFIG, make_service


@asynccontextmanager
async def client_for(
    env: PackageEnv, email: str, role: str, auth_type: str
) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(router)
    app.state.package_service = await make_service(env)

    @app.middleware("http")
    async def authenticate(request, call_next):  # type: ignore[no-untyped-def]
        request.state.user = AuthenticatedUser(email, role, auth_type=auth_type)
        return await call_next(request)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


async def test_only_the_owner_applies_and_a_viewer_changes_nothing(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env:
        async with client_for(env, OWNER, "user", "api_key") as owner:
            response = await owner.post(
                "/api/v1/package-plans",
                json={"package_id": "cognis.journal", "action": "configure", "config": NEW_CONFIG},
            )
            assert response.status_code == 200, response.text
            plan = response.json()
            assert plan["created_by_agent_id"] is None
            apply_path = f"/api/v1/package-plans/{plan['plan_id']}/apply"
            body = {"plan_hash": plan["plan_hash"]}

        async with client_for(env, VIEWER, "viewer", "session") as viewer:
            for path, payload in (
                ("/api/v1/package-plans", {"package_id": "cognis.journal", "action": "configure"}),
                (apply_path, body),
                (f"/api/v1/package-plans/{plan['plan_id']}/discard", None),
            ):
                refused = await viewer.post(path, json=payload)
                assert refused.status_code == 403, (path, refused.text)
        # Another person, an administrator included, does not see the owner's plan.
        for role, auth_type in (("admin", "session"), ("user", "api_key")):
            async with client_for(env, OTHER, role, auth_type) as other:
                missing = await other.post(apply_path, json=body)
                assert missing.status_code == 404, (role, auth_type, missing.text)
                read = await other.get(f"/api/v1/package-plans/{plan['plan_id']}")
                assert read.status_code == 404, (role, auth_type)
        async with env.factory() as db:
            stored = await db.get(PackagePlanRow, plan["plan_id"])
            assert stored is not None and stored.status == "pending"
            assert await db.scalar(sa.select(sa.func.count()).select_from(Schedule)) == 0
            assert (
                await db.scalar(sa.select(sa.func.count()).select_from(PackageConfigurationRow))
                == 0
            )

        async with client_for(env, OWNER, "user", "api_key") as owner:
            stale = await owner.post(apply_path, json={"plan_hash": "f" * 64})
            assert (stale.status_code, stale.json()["detail"]["code"]) == (409, "plan_stale")
            applied = await owner.post(apply_path, json=body)
            assert applied.status_code == 200, applied.text
            assert applied.json()["status"] == "applied"
            assert applied.json()["applied_by_agent_id"] is None
            async with env.factory() as db:
                origins = set(
                    await db.execute(
                        sa.select(Schedule.creation_origin, Schedule.configured_by_agent_id)
                    )
                )
            assert origins == {("owner_configured", None)}
            again = await owner.post(apply_path, json=body)
            assert (again.status_code, again.json()["detail"]["code"]) == (
                409,
                "plan_not_pending",
            )
            configurations = (await owner.get("/api/v1/package-configurations")).json()
            assert [item["status"] for item in configurations] == ["active"]
            assert configurations[0]["entry"]["kind"] == "deliverable"
            version = configurations[0]["package_version"]
            assert configurations[0]["icon_url"] == (
                f"/api/v1/store/packages/{configurations[0]['package_id']}"
                f"/versions/{version}/media/media/icon.svg"
            )

        async with client_for(env, OTHER, "user", "session") as other:
            assert (await other.get("/api/v1/package-configurations")).json() == []
            missing = await other.get(f"/api/v1/package-configurations/{configurations[0]['id']}")
            assert missing.status_code == 404

        # The entry document names the configuration for those who may read it, nobody else.
        service = await make_service(env)
        entry_id = configurations[0]["entry"]["id"]
        assert await service.entry_configuration_id(OWNER, entry_id) == configurations[0]["id"]
        assert await service.entry_configuration_id(OTHER, entry_id) is None
        assert await service.entry_configuration_id(OWNER, "dlv_not_an_entry") is None


def test_an_api_key_plans_and_applies_and_a_viewers_key_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Through the controller's own authentication, as any API client calls it."""
    from fastapi.testclient import TestClient

    from cognis.api.app import create_app
    from cognis.security import generate_api_key_material
    from cognis.settings_schema import OFFICIAL_STORE_ENABLED_KEY
    from cognis.store.queries import create_agent, create_api_key, create_user, upsert_setting

    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as client:
        app: Any = client.app

        async def seed() -> dict[str, str]:
            keys = {}
            async with app.state.session_factory() as db:
                for email, role in ((OWNER, "user"), (VIEWER, "viewer")):
                    hashed = app.state.password_hasher.hash("password123")
                    await create_user(db, email, email, hashed, role=role)
                    key_id, key = generate_api_key_material()
                    hashed_key = app.state.password_hasher.hash(key)
                    await create_api_key(db, email, hashed_key, "CLI", key_id=key_id)
                    keys[email] = key
                for agent_id in (ATLAS, BROOK, CEDAR, DUNE):
                    await create_agent(
                        db, agent_id=agent_id, owner_email=OWNER, name=agent_id, status="active"
                    )
                # The live Cognis Store features its own app, not the bundled journal.
                await upsert_setting(db, OFFICIAL_STORE_ENABLED_KEY, False, "packages")
                await db.commit()
            return keys

        async def origins() -> set[tuple[str, str | None]]:
            async with app.state.session_factory() as db:
                rows = await db.execute(
                    sa.select(Schedule.creation_origin, Schedule.configured_by_agent_id)
                )
                return {(origin, agent) for origin, agent in rows}

        keys = client.portal.call(seed)
        owner, viewer = {"X-API-Key": keys[OWNER]}, {"X-API-Key": keys[VIEWER]}
        planned = client.post(
            "/api/v1/package-plans",
            json={"package_id": "cognis.journal", "action": "configure", "config": NEW_CONFIG},
            headers=owner,
        )
        assert planned.status_code == 200, planned.text
        plan = planned.json()
        apply_path = f"/api/v1/package-plans/{plan['plan_id']}/apply"
        body = {"plan_hash": plan["plan_hash"]}

        refused = client.post(apply_path, json=body, headers=viewer)
        assert refused.status_code == 403, refused.text
        assert client.portal.call(origins) == set()
        applied = client.post(apply_path, json=body, headers=owner)

        assert applied.status_code == 200, applied.text
        assert (applied.json()["status"], applied.json()["applied_by_agent_id"]) == (
            "applied",
            None,
        )
        assert client.portal.call(origins) == {("owner_configured", None)}

        for headers, count in ((owner, 1), (viewer, 0)):
            store = client.get("/api/v1/store/catalog", headers=headers)
            assert store.status_code == 200, store.text
            listing = store.json()["featured"]
            assert listing["package_id"] == "cognis.journal"
            assert listing["configuration_count"] == count
            icon = client.get(listing["icon_url"], headers=headers)
            assert icon.status_code == 200, icon.text
            assert icon.headers["content-security-policy"] == "sandbox"


UPSTREAM = "/private/journal-store"


async def test_adopting_data_that_is_not_a_journal_is_refused_with_guidance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from cognis.core.data_sql import sql_error
    from cognis.core.packages import live as live_module
    from tests.unit.journal_package_fixtures import Legacy, build_legacy_journal

    async with package_env(tmp_path) as env:
        notes = await Legacy(env).sql(
            {
                "sql": "CREATE TABLE notes AS SELECT 'private note' AS body",
                "save_as": {"format": "duckdb"},
            }
        )
        legacy = await build_legacy_journal(env)
        async with client_for(env, OWNER, "user", "session") as owner:

            async def adopt(journal: str) -> httpx.Response:
                return await owner.post(
                    "/api/v1/package-plans",
                    json={
                        "package_id": "cognis.journal",
                        "action": "adopt",
                        "adopt": {"journal": journal},
                    },
                )

            invalid = await adopt(notes["artifact_id"])
            # A journal that cannot be read right now is not called invalid, however
            # the read fails: the engine, staging the source, or storage itself.
            real = live_module.controller_sql

            def engine() -> Any:
                return sql_error(
                    "sql_invalid_statement",
                    message=f"IO Error: cannot open {UPSTREAM}",
                    fields={"error_class": "IOException"},
                )

            def staging() -> Any:
                return sql_error("sql_invalid_source")

            def storage() -> Any:
                raise OSError(f"cannot read {UPSTREAM}")

            failures = {"engine": engine, "staging": staging, "storage": storage}
            temporary = {}
            for name, failure in failures.items():

                async def unavailable(
                    arguments: dict[str, Any], failure: Any = failure, **kwargs: Any
                ) -> Any:
                    if "j.meta" not in str(arguments.get("sql")):
                        return await real(arguments, **kwargs)
                    return failure()

                monkeypatch.setattr(live_module, "controller_sql", unavailable)
                with caplog.at_level(logging.DEBUG):
                    temporary[name] = await adopt(legacy.journal)
                monkeypatch.undo()

    def refusal(response: httpx.Response) -> tuple[int, str, str]:
        detail = response.json()["detail"]
        return response.status_code, detail["code"], detail["message"]

    assert refusal(invalid) == (
        422,
        "adopt_invalid",
        "Existing journal: This file does not contain the data the app needs. "
        "Choose a file from an existing setup or start a new one.",
    )
    for name, response in temporary.items():
        assert refusal(response) == (
            409,
            "resource_unavailable",
            "Existing journal: The app cannot open its data right now. Try again.",
        ), name
    logged = [repr(record.__dict__) for record in caplog.records]
    assert any("package data read failed" in line for line in logged)
    assert not [line for line in logged if UPSTREAM in line]
