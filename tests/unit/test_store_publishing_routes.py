"""Publish, install, update and remove instance packages through the Store routes (B7).

Real routes, services and database; archives are packed from the synthetic notes
package. Every test runs on SQLite and, with ``COGNIS_TEST_POSTGRES_URL``, on
PostgreSQL.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI, Request, Response
from starlette.middleware.base import RequestResponseEndpoint

from cognis.api.authentication import AuthenticatedUser
from cognis.api.package_models import PackagePlanRequest
from cognis.api.routes.store import router
from cognis.core.packages import releases
from cognis.core.packages.catalog import StoreCatalogService
from cognis.core.packages.service import PackageRuntime, PackageService
from cognis.store.models import PackageConfigurationRow, PackageVersionRow, SkillRow
from cognis.store.queries import create_skill
from tests.unit.instance_package_fixtures import PACKAGE_ID, SKILL_ID, notes_release
from tests.unit.package_env import ATLAS, OTHER, OWNER, VIEWER, PackageEnv, package_env
from tests.unit.test_package_instances import upload

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
STORE = "/api/v1/store"
PRODUCT = f"{STORE}/packages/{PACKAGE_ID}"
USER = {"type": "user", "id": None}


@pytest.fixture(autouse=True)
def _cold_release_cache() -> None:
    releases._cache.clear()


@asynccontextmanager
async def store_as(
    env: PackageEnv, email: str, role: str = "user", auth_type: str = "session"
) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(router)
    packages = PackageService(
        PackageRuntime(
            env.factory, env.store, env.official_store, controller_owner_id="controller:test"
        )
    )
    app.state.package_service = packages
    app.state.store_catalog_service = StoreCatalogService(packages)

    @app.middleware("http")
    async def authenticate(request: Request, call_next: RequestResponseEndpoint) -> Response:
        request.state.user = AuthenticatedUser(email, role, auth_type=auth_type)
        return await call_next(request)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


async def publish(
    client: httpx.AsyncClient,
    env: PackageEnv,
    tmp_path: Path,
    version: str,
    *,
    visibility: str = "private",
    targets: list[str] | None = None,
    validate_only: bool = False,
    **package: Any,
) -> httpx.Response:
    # A personal app's later versions come from its source file, edited in place; an
    # archive from elsewhere is imported with package_release instead.
    async with env.factory() as db:
        own = sorted(
            await db.scalars(
                sa.select(PackageVersionRow).where(PackageVersionRow.package_id == PACKAGE_ID)
            ),
            key=lambda row: releases.version_key(row.version),
            reverse=True,
        )
        head = await releases.source_head(db, OWNER, own)
    artifact_id = await upload(
        env,
        notes_release(tmp_path, version, **package),
        supersedes=None if head is None else head.artifact_id,
    )
    return await client.post(
        f"{STORE}/publish",
        json={
            "archive_artifact_id": artifact_id,
            "visibility": visibility,
            "targets": targets or [],
            "validate_only": validate_only,
        },
    )


def code_of(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["detail"]["code"]


@BACKENDS
async def test_publish_private_get_set_up_and_update_with_grown_capabilities(
    tmp_path: Path, backend: str
) -> None:
    async with (
        package_env(tmp_path, backend) as env,
        store_as(env, OWNER) as alice,
        store_as(env, OTHER) as bob,
    ):
        published = await publish(alice, env, tmp_path, "1.0.0")
        assert published.status_code == 200, published.text
        body = published.json()
        assert body["report"]["ok"] is True
        assert (body["report"]["package_id"], body["report"]["version"]) == (
            PACKAGE_ID,
            "1.0.0",
        )
        listing = body["listing"]
        assert (listing["source"], listing["latest_version"], listing["installed_version"]) == (
            "instance",
            "1.0.0",
            None,
        )
        assert listing["publisher"]["name"] == "Alice"

        catalog = (await alice.get(f"{STORE}/catalog")).json()
        assert [item["package_id"] for item in catalog["listings"]] == [PACKAGE_ID]
        assert (await bob.get(f"{STORE}/catalog")).json()["listings"] == []

        product = (await alice.get(PRODUCT)).json()
        assert product["executable"] is False
        assert product["got"] is None and product["audiences"] == []
        assert product["can_install"] == [USER]
        assert product["publisher_can_manage"] is True
        assert product["publisher_visibility"] == {
            "visibility": "private",
            "targets": [],
            "target_usernames": {},
        }
        assert product["information"]["source_label"] == "Shared in this Cognis"
        assert [
            (v["version"], v["capabilities_grew"], v["withdrawn"]) for v in product["versions"]
        ] == [("1.0.0", False, False)]

        installed = await alice.post(
            f"{PRODUCT}/install", json={"version": "1.0.0", "audience": USER}
        )
        assert installed.status_code == 200, installed.text
        product = installed.json()
        assert product["got"] == {"version": "1.0.0", "pending_version": None}
        assert product["audiences"] == [
            {
                "audience": USER,
                "label": "You",
                "version": "1.0.0",
                "pending_version": None,
                "can_manage": True,
                "update": None,
            }
        ]
        assert product["can_install"] == []
        assert product["executable"] is False

        service = alice._transport.app.state.package_service  # type: ignore[attr-defined]
        plan = await service.create_plan(
            OWNER,
            PackagePlanRequest.model_validate(
                {
                    "package_id": PACKAGE_ID,
                    "action": "configure",
                    "config": {"agent_id": ATLAS},
                }
            ),
        )
        result = await service.apply_plan(OWNER, plan.plan_id, plan.plan_hash)
        assert result.status == "applied"

        # 1.1.0 declares a network host and a program tool: capabilities grew.
        second = await publish(alice, env, tmp_path, "1.1.0", hosts=["api.example.org"])
        assert second.status_code == 200, second.text
        updated = await alice.post(f"{PRODUCT}/update", json={"version": "1.1.0"})
        assert updated.status_code == 200, updated.text
        assert updated.json() == {
            "package_id": PACKAGE_ID,
            "version": "1.1.0",
            "changes": [
                {
                    "audience": USER,
                    "version": "1.0.0",
                    "pending_version": "1.1.0",
                    "outcome": "pending",
                }
            ],
        }
        product = (await alice.get(PRODUCT)).json()
        assert product["got"] == {"version": "1.0.0", "pending_version": "1.1.0"}
        assert product["executable"] is True
        # The page is told what the update adds by the rule that decides consent.
        assert product["audiences"][0]["update"] == {
            "to_version": "1.1.0",
            "needs_ok": True,
            "becomes_executable": True,
            "items": [
                {"code": "network", "new_capability": True, "items": []},
                {"code": "runs_program_tools", "new_capability": True, "items": []},
            ],
        }
        newest, oldest = product["versions"]
        assert (newest["version"], newest["capabilities_grew"]) == ("1.1.0", True)
        assert (oldest["version"], oldest["capabilities_grew"]) == ("1.0.0", False)
        assert {item["code"] for item in newest["capabilities"]} >= {
            "runs_program_tools",
            "network",
        }
        assert [c["code"] for c in oldest["capabilities"]] == [
            "creates_schedules",
            "runs_agents",
        ]
        assert (await alice.get(f"{STORE}/catalog")).json()["listings"][0][
            "update_available"
        ] is True

        # Accepting names what was reviewed; without it, or with another start, nothing is accepted.
        unnamed = await alice.post(f"{PRODUCT}/update", json={"version": "1.1.0", "accept": True})
        assert code_of(unnamed) == (422, "expected_required")
        stale = await alice.post(
            f"{PRODUCT}/update",
            json={
                "version": "1.1.0",
                "accept": True,
                "expected": [{"audience": USER, "from_version": "0.9.0"}],
            },
        )
        assert code_of(stale) == (409, "pending_changed")
        assert (await alice.get(PRODUCT)).json()["got"] == {
            "version": "1.0.0",
            "pending_version": "1.1.0",
        }

        accepted = await alice.post(
            f"{PRODUCT}/update",
            json={
                "version": "1.1.0",
                "accept": True,
                "expected": [{"audience": USER, "from_version": "1.0.0"}],
            },
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["changes"] == [
            {
                "audience": USER,
                "version": "1.1.0",
                "pending_version": None,
                "outcome": "accepted",
            }
        ]
        product = (await alice.get(PRODUCT)).json()
        assert product["got"] == {"version": "1.1.0", "pending_version": None}
        async with env.factory() as db:
            configuration = await db.get(PackageConfigurationRow, result.configuration_id)
        assert configuration is not None and configuration.package_version == "1.0.0"


@BACKENDS
async def test_visibility_decides_who_sees_a_package(tmp_path: Path, backend: str) -> None:
    async with (
        package_env(tmp_path, backend) as env,
        store_as(env, OWNER) as alice,
        store_as(env, OTHER) as bob,
    ):
        assert (await publish(alice, env, tmp_path, "1.0.0")).status_code == 200
        for response in (
            await bob.get(PRODUCT),
            await bob.post(f"{PRODUCT}/install", json={"version": "1.0.0", "audience": USER}),
            await bob.post(f"{PRODUCT}/versions/1.0.0/export"),
            await bob.get(f"{PRODUCT}/versions/1.0.0/media/media/icon.svg"),
        ):
            assert response.status_code == 404, response.text
        assert code_of(await bob.get(PRODUCT)) == (404, "package_not_found")

        people = await alice.patch(
            f"{PRODUCT}/visibility", json={"visibility": "people", "targets": [OTHER]}
        )
        assert people.status_code == 200, people.text
        by_email = (await alice.get(PRODUCT)).json()["publisher_visibility"]
        assert by_email["targets"] == [OTHER]
        username = by_email["target_usernames"][OTHER]
        by_username = await alice.patch(
            f"{PRODUCT}/visibility",
            json={"visibility": "people", "targets": [f"@{username}", OTHER]},
        )
        assert by_username.status_code == 200, by_username.text
        assert (await alice.get(PRODUCT)).json()["publisher_visibility"] == by_email
        visible = (await bob.get(PRODUCT)).json()
        assert visible["publisher_can_manage"] is False
        assert visible["publisher_visibility"] is None
        assert visible["can_install"] == [USER]
        assert (await bob.get(f"{PRODUCT}/versions/1.0.0/media/media/icon.svg")).status_code == 200
        listed = (await bob.get(f"{STORE}/catalog")).json()["listings"]
        assert [(item["package_id"], item["publisher"]["name"]) for item in listed] == [
            (PACKAGE_ID, "Alice")
        ]

        # Only the publisher changes visibility or withdraws.
        assert (
            await bob.patch(f"{PRODUCT}/visibility", json={"visibility": "everyone"})
        ).status_code == 404
        assert (await bob.post(f"{PRODUCT}/versions/1.0.0/withdraw")).status_code == 404
        assert code_of(
            await alice.patch(f"{PRODUCT}/visibility", json={"visibility": "projects"})
        ) == (422, "invalid_visibility")

        exported = await bob.post(f"{PRODUCT}/versions/1.0.0/export")
        assert exported.status_code == 200, exported.text
        assert exported.json()["artifact_id"].startswith("art_")

        assert (await publish(alice, env, tmp_path, "1.1.0")).status_code == 200
        withdrawn = await alice.post(f"{PRODUCT}/versions/1.0.0/withdraw")
        assert withdrawn.status_code == 204, withdrawn.text
        assert (await bob.get(PRODUCT)).status_code == 404
        mine = (await alice.get(PRODUCT)).json()
        assert [(v["version"], v["withdrawn"]) for v in mine["versions"]] == [
            ("1.1.0", False),
            ("1.0.0", True),
        ]
        assert mine["can_install"] == [USER]  # for 1.1.0, the version now shown


@BACKENDS
async def test_service_refusals_map_to_their_codes(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env, store_as(env, OWNER) as alice:
        first = await publish(alice, env, tmp_path, "1.0.0")
        assert first.status_code == 200, first.text
        assert code_of(await publish(alice, env, tmp_path, "1.0.0")) == (409, "version_exists")

        # 422 carries the validator's report; checking only returns it with 200.
        broken = await publish(alice, env, tmp_path, "0.9.0")
        assert code_of(broken) == (422, "validation_failed")
        report = broken.json()["detail"]["details"]["report"]
        assert report["ok"] is False and report["errors"]
        checked = await publish(alice, env, tmp_path, "0.9.0", validate_only=True)
        assert checked.status_code == 200, checked.text
        assert checked.json()["report"]["errors"] == report["errors"]
        assert checked.json()["listing"] is None
        # A file from outside the app's source is not published; package_release imports it.
        elsewhere = await upload(env, notes_release(tmp_path / "elsewhere", "1.1.0"))
        assert code_of(
            await alice.post(
                f"{STORE}/publish", json={"archive_artifact_id": elsewhere, "visibility": "private"}
            )
        ) == (409, "source_elsewhere")

        audience = {"version": "1.0.0", "audience": USER}
        assert (await alice.post(f"{PRODUCT}/install", json=audience)).status_code == 200
        assert code_of(await alice.post(f"{PRODUCT}/install", json=audience)) == (
            409,
            "already_installed",
        )
        assert code_of(await alice.post(f"{PRODUCT}/versions/1.0.0/withdraw")) == (
            409,
            "version_in_use",
        )

        service = alice._transport.app.state.package_service  # type: ignore[attr-defined]
        plan = await service.create_plan(
            OWNER,
            PackagePlanRequest.model_validate(
                {
                    "package_id": PACKAGE_ID,
                    "action": "configure",
                    "config": {"agent_id": ATLAS},
                }
            ),
        )
        assert (await service.apply_plan(OWNER, plan.plan_id, plan.plan_hash)).status == "applied"
        assert code_of(await alice.post(f"{PRODUCT}/remove", json={"audience": USER})) == (
            409,
            "in_use",
        )

        assert code_of(
            await alice.post(f"{PRODUCT}/install", json={"version": "9.9.9", "audience": USER})
        ) == (404, "package_not_found")


@BACKENDS
async def test_another_apps_skill_id_blocks_the_install(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        async with env.factory() as db:
            await create_skill(
                db,
                skill_id=SKILL_ID,
                name="Taken",
                instructions="Another app's skill.",
                source="package",
                owner_email=None,
                package_id="local.bob.other",
            )
            await db.commit()
        async with store_as(env, OWNER) as alice:
            assert (await publish(alice, env, tmp_path, "1.0.0")).status_code == 200
            blocked = await alice.post(
                f"{PRODUCT}/install", json={"version": "1.0.0", "audience": USER}
            )
            assert code_of(blocked) == (409, "skill_id_taken")
        async with env.factory() as db:
            skill = await db.scalar(sa.select(SkillRow).where(SkillRow.skill_id == SKILL_ID))
        assert skill is not None and skill.package_id == "local.bob.other"


@BACKENDS
async def test_viewers_read_and_cannot_change_while_api_keys_act_as_their_owner(
    tmp_path: Path, backend: str
) -> None:
    async with (
        package_env(tmp_path, backend) as env,
        store_as(env, OWNER) as alice,
        store_as(env, VIEWER, "viewer") as carol,
        store_as(env, OWNER, "user", "api_key") as key,
    ):
        assert (
            await publish(alice, env, tmp_path, "1.0.0", visibility="everyone")
        ).status_code == 200
        product = (await carol.get(PRODUCT)).json()
        assert product["can_install"] == []
        artifact_id = await upload(env, notes_release(tmp_path, "1.1.0"), VIEWER)
        for response in (
            await carol.post(
                f"{STORE}/publish",
                json={"archive_artifact_id": artifact_id, "visibility": "private"},
            ),
            await carol.post(f"{PRODUCT}/install", json={"version": "1.0.0", "audience": USER}),
            await carol.post(f"{PRODUCT}/update", json={"version": "1.0.0"}),
            await carol.post(f"{PRODUCT}/remove", json={"audience": USER}),
            await carol.patch(f"{PRODUCT}/visibility", json={"visibility": "private"}),
            await carol.post(f"{PRODUCT}/versions/1.0.0/withdraw"),
            await carol.post(f"{PRODUCT}/versions/1.0.0/export"),
        ):
            assert response.status_code == 403, response.text
        assert (await carol.get(f"{STORE}/catalog")).status_code == 200

        # A person's API key is that person: Get through it is the owner's own choice.
        installed = await key.post(
            f"{PRODUCT}/install", json={"version": "1.0.0", "audience": USER}
        )
        assert installed.status_code == 200, installed.text
        assert installed.json()["got"] == {"version": "1.0.0", "pending_version": None}
        assert (await key.post(f"{PRODUCT}/remove", json={"audience": USER})).status_code == 204


@BACKENDS
async def test_catalog_names_the_projects_an_app_was_made_available_to_for_people_who_can_see_them(
    tmp_path: Path, backend: str
) -> None:
    from tests.unit.test_project_apps import OUTSIDER, PROJECT, seed_project

    project = {"type": "project", "id": PROJECT}
    async with (
        package_env(tmp_path, backend) as env,
        store_as(env, OWNER) as alice,
        store_as(env, OTHER) as bob,
        store_as(env, OUTSIDER) as dave,
    ):
        await seed_project(env)
        assert (
            await publish(alice, env, tmp_path, "1.0.0", visibility="everyone")
        ).status_code == 200

        async def listing(client: httpx.AsyncClient) -> dict[str, Any]:
            (found,) = (await client.get(f"{STORE}/catalog")).json()["listings"]
            return found

        assert (await listing(alice))["available_for"] == []
        made = await alice.post(
            f"{PRODUCT}/install", json={"version": "1.0.0", "audience": project}
        )
        assert made.status_code == 200, made.text

        # The project's manager and a member see where it is available; someone outside the project does not.
        assert (await listing(alice))["available_for"] == ["Marketing"]
        assert (await listing(bob))["available_for"] == ["Marketing"]
        assert (await listing(dave))["available_for"] == []
        assert made.json()["available_for"] == ["Marketing"]
        assert (await dave.get(PRODUCT)).json()["available_for"] == []

        removed = await alice.post(f"{PRODUCT}/remove", json={"audience": project})
        assert removed.status_code == 204
        assert (await listing(bob))["available_for"] == []


@BACKENDS
async def test_the_setup_form_of_an_instance_package_is_read_once_the_person_has_got_it(
    tmp_path: Path, backend: str
) -> None:
    from cognis.core.packages.planner import PackageError

    async with package_env(tmp_path, backend) as env, store_as(env, OWNER) as alice:
        assert (
            await publish(alice, env, tmp_path, "1.0.0", visibility="everyone")
        ).status_code == 200
        service = alice._transport.app.state.package_service  # type: ignore[attr-defined]

        with pytest.raises(PackageError) as refused:
            await service.get_package(OWNER, PACKAGE_ID)
        assert (refused.value.status, refused.value.code) == (403, "package_not_installed")

        installed = await alice.post(
            f"{PRODUCT}/install", json={"version": "1.0.0", "audience": USER}
        )
        assert installed.status_code == 200, installed.text
        detail = await service.get_package(OWNER, PACKAGE_ID)
        assert (detail.id, detail.version) == (PACKAGE_ID, "1.0.0")
        assert detail.config_schema["required"] == ["agent_id"]


@BACKENDS
async def test_the_setup_form_follows_the_release_a_project_setup_would_use(
    tmp_path: Path, backend: str
) -> None:
    from tests.unit.test_project_apps import PROJECT, seed_project

    async with package_env(tmp_path, backend) as env, store_as(env, OWNER) as alice:
        await seed_project(env)
        for version in ("1.0.0", "2.0.0"):
            published = await publish(
                alice, env, tmp_path, version, visibility="everyone", tools=()
            )
            assert published.status_code == 200, published.text
        for version, audience in (
            ("1.0.0", USER),
            ("2.0.0", {"type": "project", "id": PROJECT}),
        ):
            installed = await alice.post(
                f"{PRODUCT}/install", json={"version": version, "audience": audience}
            )
            assert installed.status_code == 200, installed.text
        service = alice._transport.app.state.package_service  # type: ignore[attr-defined]

        # On their own the person has 1.0.0; in the project the plan would use 2.0.0.
        assert (await service.get_package(OWNER, PACKAGE_ID)).version == "1.0.0"
        assert (await service.get_package(OWNER, PACKAGE_ID, PROJECT)).version == "2.0.0"


@BACKENDS
async def test_accept_covers_exactly_the_audiences_that_were_reviewed(
    tmp_path: Path, backend: str
) -> None:
    from cognis.core.packages.planner import PackageError
    from tests.unit.test_project_apps import PROJECT, seed_project

    project = {"type": "project", "id": PROJECT}
    async with package_env(tmp_path, backend) as env, store_as(env, OWNER) as alice:
        await seed_project(env)
        for version, hosts in (("1.0.0", None), ("1.1.0", ["api.example.org"])):
            published = await publish(
                alice, env, tmp_path, version, visibility="everyone", hosts=hosts
            )
            assert published.status_code == 200, published.text
        for audience in (USER,):
            installed = await alice.post(
                f"{PRODUCT}/install", json={"version": "1.0.0", "audience": audience}
            )
            assert installed.status_code == 200, installed.text
        assert (await alice.post(f"{PRODUCT}/update", json={"version": "1.1.0"})).status_code == 200

        # The person reviews the one audience waiting now; then another one joins the waiting set.
        reviewed = [{"audience": USER, "from_version": "1.0.0"}]
        joined = await alice.post(
            f"{PRODUCT}/install", json={"version": "1.0.0", "audience": project}
        )
        assert joined.status_code == 200, joined.text
        assert (await alice.post(f"{PRODUCT}/update", json={"version": "1.1.0"})).status_code == 200

        refused = await alice.post(
            f"{PRODUCT}/update", json={"version": "1.1.0", "accept": True, "expected": reviewed}
        )
        assert code_of(refused) == (409, "pending_changed")
        waiting = (await alice.get(PRODUCT)).json()["audiences"]
        assert [(a["version"], a["pending_version"]) for a in waiting] == [("1.0.0", "1.1.0")] * 2

        # An agent that names nobody is refused while two audiences wait; the exact set is accepted.
        service = alice._transport.app.state.package_service  # type: ignore[attr-defined]
        with pytest.raises(PackageError) as unnamed:
            await service.store.update(OWNER, PACKAGE_ID, "1.1.0", accept=True)
        assert (unnamed.value.status, unnamed.value.code) == (409, "pending_changed")

        accepted = await alice.post(
            f"{PRODUCT}/update",
            json={
                "version": "1.1.0",
                "accept": True,
                "expected": [*reviewed, {"audience": project, "from_version": "1.0.0"}],
            },
        )
        assert accepted.status_code == 200, accepted.text
        assert {change["outcome"] for change in accepted.json()["changes"]} == {"accepted"}
        waiting = (await alice.get(PRODUCT)).json()["audiences"]
        assert [(a["version"], a["pending_version"]) for a in waiting] == [("1.1.0", None)] * 2


@BACKENDS
async def test_an_update_says_what_it_adds_inside_a_capability_the_audience_already_has(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env, store_as(env, OWNER) as alice:
        first = await publish(
            alice, env, tmp_path, "1.0.0", visibility="everyone", hosts=["api.example.org"]
        )
        assert first.status_code == 200, first.text
        second = await publish(
            alice,
            env,
            tmp_path,
            "1.1.0",
            visibility="everyone",
            hosts=["api.example.org", "cdn.example.org"],
        )
        assert second.status_code == 200, second.text
        installed = await alice.post(
            f"{PRODUCT}/install", json={"version": "1.0.0", "audience": USER}
        )
        assert installed.status_code == 200, installed.text
        preview = (await alice.get(PRODUCT)).json()["audiences"][0]["update"]
        # A host is new inside the internet capability; no capability or program is new.
        assert preview == {
            "to_version": "1.1.0",
            "needs_ok": True,
            "becomes_executable": False,
            "items": [{"code": "network", "new_capability": False, "items": ["cdn.example.org"]}],
        }


@BACKENDS
async def test_an_update_marks_only_the_program_it_adds_as_new_whatever_the_names_sort_like(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env, store_as(env, OWNER) as alice:
        hosts = ["api.example.org"]
        # "notes_zebra" reads "Zebra" (the package prefix is dropped) and "other_apple" reads "Other apple":
        # the IDs sort one way and the words the other.
        for version, tools in (
            ("1.0.0", ("notes_zebra",)),
            ("1.1.0", ("notes_zebra", "other_apple")),
        ):
            published = await publish(
                alice, env, tmp_path, version, visibility="everyone", hosts=hosts, tools=tools
            )
            assert published.status_code == 200, published.text
        installed = await alice.post(
            f"{PRODUCT}/install", json={"version": "1.0.0", "audience": USER}
        )
        assert installed.status_code == 200, installed.text
        preview = (await alice.get(PRODUCT)).json()["audiences"][0]["update"]
        assert preview["needs_ok"] is True
        assert preview["items"] == [
            {"code": "runs_program_tools", "new_capability": False, "items": ["Other apple"]}
        ]
