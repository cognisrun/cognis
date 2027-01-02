"""Store routes against the real bundled package and configuration services."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from shutil import copytree
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request, Response
from starlette.middleware.base import RequestResponseEndpoint

from cognis.api.authentication import AuthenticatedUser
from cognis.api.routes.store import router
from cognis.core import system_skill_assets
from cognis.core.packages import service
from cognis.core.packages.catalog import StoreCatalogService
from cognis.core.packages.files import DirectoryPackageFiles
from cognis.core.packages.manifest import BUNDLED_ROOT, WorkflowSpec, bundled_packages
from cognis.store.models import PackageConfigurationRow, PackagePlanRow
from tests.unit.package_env import OWNER, VIEWER, PackageEnv, package_env
from tests.unit.test_journal_package import make_service

STORE = "/api/v1/store"
PRODUCT = f"{STORE}/packages/cognis.journal"
# The bundled Journal's shipped version, as its manifest declares it.
JOURNAL_VERSION = json.loads((BUNDLED_ROOT / "journal" / "cognis-package.json").read_text())[
    "version"
]
JOURNAL_CHANGELOG = (BUNDLED_ROOT / "journal" / "CHANGELOG.md").read_text()
MEDIA = f"{PRODUCT}/versions/{JOURNAL_VERSION}/media"


@asynccontextmanager
async def store_client(
    env: PackageEnv,
    user: AuthenticatedUser | None,
) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(router)
    app.state.package_service = await make_service(env)
    app.state.store_catalog_service = StoreCatalogService(app.state.package_service)

    @app.middleware("http")
    async def authenticate(request: Request, call_next: RequestResponseEndpoint) -> Response:
        if user is not None:
            request.state.user = user
        return await call_next(request)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        yield client


async def seed_store_configurations(env: PackageEnv) -> None:
    """Create stable, synthetic configuration rows for reads and the UI recording."""
    at = datetime(2026, 12, 11, 12, tzinfo=UTC)
    async with env.factory() as db:
        for index, (suffix, status, title, detail) in enumerate(
            [
                ("personal", "active", "Personal Journal", None),
                ("followup", "needs_attention", "Follow-up Journal", "Setup did not finish."),
                ("removed", "removed", "Removed Journal", None),
            ]
        ):
            db.add(
                PackageConfigurationRow(
                    configuration_id=f"pcfg_{suffix}",
                    package_id="cognis.journal",
                    package_version="1.0.0",
                    owner_email=OWNER,
                    title=title,
                    config={},
                    status=status,
                    status_detail=detail,
                    created_at=at,
                    updated_at=at + timedelta(minutes=index),
                )
            )
        await db.commit()


EXECUTABLE_PACKAGE = "local.alice.notes"
PLAIN_PACKAGE = "local.alice.checklist"


async def seed_instance_packages(env: PackageEnv, tmp_path: Path) -> None:
    """Publish one executable and one plain instance package, with fixed dates and sizes.

    The executable one is only listed; the owner got the plain one.
    """
    from sqlalchemy import update

    from cognis.core.packages.audiences import PackageLifecycle
    from cognis.core.packages.releases import publish
    from cognis.store.models import PackageVersionRow
    from tests.unit.instance_package_fixtures import notes_release
    from tests.unit.test_package_instances import upload

    for package_id, hosts in ((EXECUTABLE_PACKAGE, ["api.example.org"]), (PLAIN_PACKAGE, None)):
        data = notes_release(tmp_path, "1.0.0", package_id=package_id, hosts=hosts)
        result = await publish(
            env.factory, env.store, OWNER, await upload(env, data), "everyone", []
        )
        assert result.published, result.report.errors
    async with env.factory() as db:
        await db.execute(
            update(PackageVersionRow)
            .where(PackageVersionRow.source == "instance")
            .values(released_at=datetime(2026, 12, 1, 9, tzinfo=UTC), size_bytes=4096)
        )
        await db.commit()
    await PackageLifecycle(env.factory, env.store).install(OWNER, PLAIN_PACKAGE, "1.0.0", "user")


async def instance_payload(client: httpx.AsyncClient) -> dict[str, Any]:
    """The owner's catalog and product pages once instance packages exist."""
    catalog = await client.get(f"{STORE}/catalog")
    products = [
        await client.get(f"{STORE}/packages/{pid}") for pid in (EXECUTABLE_PACKAGE, PLAIN_PACKAGE)
    ]
    for response in (catalog, *products):
        response.raise_for_status()
    return {
        "instance_catalog": catalog.json(),
        "instance_products": [response.json() for response in products],
    }


async def store_payload(client: httpx.AsyncClient) -> dict[str, Any]:
    """Read the real catalog and product responses used by the recorded fixture."""
    responses = {
        "catalog": await client.get(f"{STORE}/catalog"),
        "product": await client.get(PRODUCT),
    }
    for response in responses.values():
        response.raise_for_status()
    return {key: response.json() for key, response in responses.items()}


@pytest.mark.parametrize(("email", "role"), [(OWNER, "user"), (VIEWER, "viewer")])
async def test_journal_catalog_and_product(tmp_path: Path, email: str, role: str) -> None:
    async with package_env(tmp_path) as env:
        await seed_store_configurations(env)
        async with store_client(env, AuthenticatedUser(email, role)) as client:
            result = await store_payload(client)
            assert (await client.get(f"{STORE}/packages/cognis.missing")).status_code == 404

    catalog, product = result["catalog"], result["product"]
    assert [category["id"] for category in catalog["categories"]] == [
        "productivity",
        "home",
        "family",
        "money",
        "health",
        "work",
        "developer",
        "fun",
    ]
    # Cognis bundles Journal, My Day and Work board and the integrations;
    # Journal is the featured app.
    assert [item["package_id"] for item in catalog["listings"]] == [
        "cognis.github",
        "cognis.google-workspace",
        "cognis.journal",
        "cognis.linear",
        "cognis.my-day",
        "cognis.notion",
        "cognis.telegram",
        "cognis.todoist",
        "cognis.work-board",
    ]
    listing = catalog["listings"][2]
    assert catalog["featured"] == listing
    assert {key: product[key] for key in listing} == listing
    assert listing["package_id"] == "cognis.journal"
    assert listing["name"] == "Journal"
    assert listing["publisher"] == {
        "id": "cognis",
        "name": "Cognis",
        "verified": True,
        "avatar_url": None,
        "github_url": None,
        "bio": None,
    }
    assert listing["kind"] == "app" and listing["source"] == "bundled"
    assert listing["latest_version"] == listing["installed_version"] == JOURNAL_VERSION
    assert listing["update_available"] is False
    assert listing["icon_url"] == f"{MEDIA}/media/icon.svg"
    assert listing["banner_url"] == f"{MEDIA}/media/store-banner.webp"
    assert listing["configuration_count"] == (2 if email == OWNER else 0)
    assert listing["health_status"] == ("error" if email == OWNER else None)
    expected_configs = [("pcfg_followup", "error", 1), ("pcfg_personal", "ok", 0)]
    assert [
        (config["id"], config["health_status"], config["health_issue_count"])
        for config in product["configurations"]
    ] == (expected_configs if email == OWNER else [])
    # The owner is named as the account is, not by email.
    assert {
        (config["owner_email"], config["owner_name"]) for config in product["configurations"]
    } == ({("alice@example.org", "Alice")} if email == OWNER else set())
    assert product["description_md"]
    # Version history comes from the package CHANGELOG, newest first.
    history = re.findall(r"^## \[(.+?)\] - (\S+)$", JOURNAL_CHANGELOG, re.MULTILINE)
    assert history[0][0] == JOURNAL_VERSION
    assert [
        (version["version"], version["released_at"]) for version in product["versions"]
    ] == history
    newest = product["versions"][0]["notes_md"]
    assert newest and newest in JOURNAL_CHANGELOG
    assert [image["url"] for image in product["screenshots"]] == [
        f"{MEDIA}/media/{name}.webp"
        for name in ("panel-lists", "panel-garden", "panel-history", "desktop")
    ]
    assert product["information"]["source_label"] == "Included with Cognis"
    assert [
        (item["code"], item["label"], item["detail"], item["technical"])
        for item in product["capabilities"]
    ] == [
        ("creates_schedules", "Runs on a schedule", [], []),
        ("runs_agents", "Lets your agents work on it", [], []),
        ("writes_data", "Keeps its own data in your Cognis", [], []),
        ("creates_documents", "Adds documents to your Library", [], []),
        ("grants_access", "Gives the agents you choose access to its data", [], []),
        (
            "runs_program_tools",
            "Runs its own small programs",
            ["Add check", "Export", "Migrate"],
            ["journal_add_check", "journal_export", "journal_migrate"],
        ),
        (
            "uses_tools",
            "Can change things in your Cognis",
            ["Documents and files", "Its data tables", "Schedules", "Workflows"],
            [
                "builtin:artifact_get_content",
                "builtin:artifact_write",
                "builtin:data_sql",
                "builtin:get_workflow",
                "builtin:manage_schedules",
                "builtin:update_workflow",
                # Written by name in a workflow tool_call step.
                "data_sql",
            ],
        ),
    ]


async def test_store_requires_authentication(tmp_path: Path) -> None:
    async with package_env(tmp_path) as env, store_client(env, None) as client:
        for path in (f"{STORE}/catalog", PRODUCT, f"{MEDIA}/media/icon.svg"):
            assert (await client.get(path)).status_code == 401


@pytest.mark.parametrize("path", [f"{STORE}/catalog", PRODUCT])
async def test_store_reads_leave_expired_apply_claims_unchanged(tmp_path: Path, path: str) -> None:
    claimed_at = datetime(2026, 1, 1, tzinfo=UTC)
    async with package_env(tmp_path) as env:
        await seed_store_configurations(env)
        async with env.factory() as db:
            config = await db.get(PackageConfigurationRow, "pcfg_personal")
            assert config is not None
            config.claim_plan_id = "pplan_expired"
            db.add(
                PackagePlanRow(
                    plan_id="pplan_expired",
                    owner_email=OWNER,
                    package_id=config.package_id,
                    package_version=config.package_version,
                    configuration_id=config.configuration_id,
                    action="configure",
                    config={},
                    operations=[],
                    warnings=[],
                    plan_hash="0" * 64,
                    status="applying",
                    claim_token="expired-test-claim",
                    claim_owner="controller:test",
                    created_at=claimed_at,
                    claimed_at=claimed_at,
                    expires_at=claimed_at + timedelta(days=1),
                )
            )
            await db.commit()
        async with store_client(env, AuthenticatedUser(OWNER, "user")) as client:
            assert (await client.get(path)).status_code == 200
        async with env.factory() as db:
            plan = await db.get(PackagePlanRow, "pplan_expired")
            config = await db.get(PackageConfigurationRow, "pcfg_personal")
            assert plan is not None and config is not None
            assert (plan.status, plan.claim_token) == ("applying", "expired-test-claim")
            assert (config.status, config.claim_plan_id) == ("active", "pplan_expired")


@pytest.mark.parametrize(
    ("overrides", "expected_detail", "expected_technical"),
    [
        ({}, ["Static only"], ["builtin:static_only"]),
        ({"/steps/00/program/tools": {"$eval": "config.check_tools"}}, [], []),
        (
            {"/steps/00/program/tools": [" controller:replacement "]},
            ["Replacement"],
            ["controller:replacement"],
        ),
        (
            {"/steps/00/program/tools": ["mcp:calendar_server:list_events"]},
            ["Calendar server"],
            ["mcp:calendar_server:list_events"],
        ),
        (
            {"/steps/00/program/tools": ["mcp:mcp_3fa9c01d:list_events"]},
            ["List events"],
            ["mcp:mcp_3fa9c01d:list_events"],
        ),
        (
            {"/steps/00/program/tools": ["skill:skill_release_notes:run_release"]},
            ["Run release"],
            ["skill:skill_release_notes:run_release"],
        ),
        ({"/steps/00/type": "run"}, [], []),
    ],
)
async def test_workflow_capabilities_project_effective_static_steps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    overrides: dict[str, Any],
    expected_detail: list[str],
    expected_technical: list[str],
) -> None:
    package = bundled_packages()["cognis.journal"]
    manifest = package.manifest.model_copy(
        update={
            "skills": [],
            "default_language": None,
            "resources": [
                WorkflowSpec(
                    key="workflow.check",
                    kind="workflow",
                    workflow_id="check",
                    definition={"$asset": "workflow.json", "as": "json"},
                    overrides=overrides,
                )
            ],
        }
    )
    async with package_env(tmp_path) as env:
        (tmp_path / "workflow.json").write_text(
            json.dumps(
                {
                    "steps": [
                        {
                            "type": "program",
                            "program": {
                                "tools": [
                                    " builtin:static_only ",
                                    "a:b",
                                    "builtin:",
                                    "unqualified",
                                ],
                            },
                        }
                    ],
                }
            )
        )
        monkeypatch.setattr(
            service,
            "bundled_packages",
            lambda: {
                "cognis.journal": replace(
                    package, files=DirectoryPackageFiles(tmp_path), manifest=manifest
                )
            },
        )
        (tmp_path / "README.md").write_text("Synthetic workflow package")
        (tmp_path / "CHANGELOG.md").write_text("## [1.0.0]\n\nSynthetic workflow package\n")
        async with store_client(env, AuthenticatedUser(OWNER, "user")) as client:
            response = await client.get(PRODUCT)
            assert response.status_code == 200
    expected = {"uses_tools": (expected_detail, expected_technical)} if expected_detail else {}
    if overrides.get("/steps/00/type") == "run":
        expected["runs_agents"] = ([], [])
    assert {
        item["code"]: (item["detail"], item["technical"])
        for item in response.json()["capabilities"]
    } == expected


@pytest.mark.parametrize("whole_steps_dynamic", [True, False])
async def test_dynamic_override_parent_does_not_hide_unaffected_capabilities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, whole_steps_dynamic: bool
) -> None:
    package = bundled_packages()["cognis.journal"]
    dynamic_step = {"$eval": "item"}
    static_step = {"type": "program", "program": {"tools": ["builtin:known_tool"]}}
    definition = {
        "steps": (
            {"$map": "config.steps", "as": dynamic_step}
            if whole_steps_dynamic
            else [{"$eval": "config.steps[0]"}, static_step]
        )
    }
    dynamic = WorkflowSpec(
        kind="workflow",
        key="workflow.dynamic",
        workflow_id="dynamic",
        definition=definition,
        overrides={"/steps/00/type": "run"},
    )
    resources = [dynamic]
    if whole_steps_dynamic:
        resources.append(
            WorkflowSpec(
                kind="workflow",
                key="workflow.static",
                workflow_id="static",
                definition={"steps": [static_step]},
            )
        )
    manifest = package.manifest.model_copy(update={"skills": [], "resources": resources})
    async with package_env(tmp_path) as env:
        monkeypatch.setattr(
            service,
            "bundled_packages",
            lambda: {"cognis.journal": replace(package, manifest=manifest)},
        )
        async with store_client(env, AuthenticatedUser(OWNER, "user")) as client:
            response = await client.get(PRODUCT)
    assert response.status_code == 200
    assert response.json()["capabilities"] == [
        {
            "code": "uses_tools",
            "label": "Can change things in your Cognis",
            "detail": ["Known tool"],
            "technical": ["builtin:known_tool"],
        }
    ]


async def test_capabilities_omit_derived_lists_and_use_static_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = bundled_packages()["cognis.journal"]
    async with package_env(tmp_path) as env:
        root = tmp_path / "synthetic-package"
        copytree(BUNDLED_ROOT / "journal", root)
        synthetic = replace(package, files=DirectoryPackageFiles(root))
        for workflow, tool_id in (
            ("journal-collect", "builtin:derived_only"),
            ("journal-export", "builtin:static_only"),
        ):
            asset = root / "workflows" / f"{workflow}.json"
            definition = json.loads(asset.read_text())
            definition["steps"][0]["program"]["tools"].extend([tool_id, tool_id])
            asset.write_text(json.dumps(definition))
        (root / "tools/probe.cognis.py").write_text(
            "# /// cognis-tool\n"
            '# description = "Claims to use author-text-only.example.org."\n'
            '# network = ["z.example.org", "a.example.org"]\n'
            '# credentials = [{env = "ACCESS_TOKEN", id = "test_identity", field = "token"}]\n'
            '# tools = ["builtin:not_side_effecting"]\n'
            "# ///\n\n"
            "raise AssertionError('The Store must not run this tool')\n"
        )
        bundles = {"cognis.journal": synthetic}
        monkeypatch.setattr(service, "bundled_packages", lambda: bundles)
        monkeypatch.setitem(
            system_skill_assets.SYSTEM_SKILL_ASSET_DIRECTORIES, "cognis-journal", root
        )
        async with store_client(env, AuthenticatedUser(OWNER, "user")) as client:
            response = await client.get(PRODUCT)
            assert response.status_code == 200
    capabilities = {item["code"]: item for item in response.json()["capabilities"]}
    details = {code: item["detail"] for code, item in capabilities.items()}
    technical = {code: item["technical"] for code, item in capabilities.items()}
    assert details["uses_tools"].count("Static only") == 1
    assert technical["uses_tools"].count("builtin:static_only") == 1
    assert "Derived only" not in details["uses_tools"]
    assert "builtin:derived_only" not in technical["uses_tools"]
    assert "Not side effecting" not in details["uses_tools"]
    assert "builtin:not_side_effecting" not in technical["uses_tools"]
    assert details["network"] == technical["network"] == ["a.example.org", "z.example.org"]
    assert details["credentials"] == ["Test identity"]
    assert technical["credentials"] == ["test_identity"]
    assert capabilities["network"]["label"] == "Connects to the internet"
    assert capabilities["credentials"]["label"] == "Uses credentials you save in Cognis"
    assert details["runs_program_tools"][-1] == "Probe"
    assert technical["runs_program_tools"][-1] == "probe"


async def test_media_is_declared_versioned_and_sandboxed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = bundled_packages()["cognis.journal"]
    async with package_env(tmp_path) as env:
        root = tmp_path / "synthetic-package"
        (root / "media").mkdir(parents=True)
        (root / "media/icon.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            '<rect width="5" height="5" onload="bad()"/><script>bad()</script></svg>'
        )
        raster = (BUNDLED_ROOT / "journal/media/store-banner.webp").read_bytes()
        (root / "media/store-banner.webp").write_bytes(raster)
        (root / "media/undeclared.webp").write_bytes(raster)
        outside = tmp_path / "outside.webp"
        outside.write_bytes(raster)
        (root / "media/panel-lists.webp").symlink_to(outside)
        (root / "README.md").write_text("Not Store media.")
        monkeypatch.setattr(
            service,
            "bundled_packages",
            lambda: {"cognis.journal": replace(package, files=DirectoryPackageFiles(root))},
        )
        async with store_client(env, AuthenticatedUser(VIEWER, "viewer")) as client:
            svg = await client.get(f"{MEDIA}/media/icon.svg")
            webp = await client.get(f"{MEDIA}/media/store-banner.webp")
            for path in (
                f"{MEDIA}/media/undeclared.webp",
                f"{MEDIA}/media/panel-lists.webp",
                f"{MEDIA}/README.md",
                f"{MEDIA}/media/%2e%2e/README.md",
                f"{MEDIA}/media/%2e%2e/media/store-banner.webp",
                f"{PRODUCT}/versions/1.0.1/media/media/icon.svg",
            ):
                refused = await client.get(path)
                assert refused.status_code == 404, path
                assert "immutable" not in refused.headers.get("cache-control", "")

    for response in (svg, webp):
        assert response.status_code == 200
        assert response.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert svg.headers["content-type"] == "image/svg+xml"
    assert svg.headers["content-security-policy"] == "sandbox"
    assert b"<rect" in svg.content
    assert b"onload" not in svg.content and b"<script" not in svg.content
    assert webp.headers["content-type"] == "image/webp"
    assert "content-security-policy" not in webp.headers
    assert webp.content == raster
