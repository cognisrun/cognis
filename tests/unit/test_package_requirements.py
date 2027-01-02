"""An app's ``requires``: binding to the person's integrations, in plans and in health."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cognis.api.package_models import PackagePlanRequest
from cognis.core.packages import manifest as manifest_module
from cognis.core.packages import service as service_module
from cognis.core.packages.manifest import load_package_dir
from cognis.core.packages.planner import PackageError
from cognis.store.models import WorkflowRow
from tests.unit.package_env import OWNER, package_env
from tests.unit.test_package_integration_apply import (
    _SHIPPED,
    Recorder,
    _manifest,
    _seed,
    _service,
)
from tests.unit.test_package_integration_apply import (
    _config as _integration_config,
)

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
APP = "test.example-planner"


def _app() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "id": APP,
        "name": "Example Planner",
        "publisher": "test",
        "version": "1.0.0",
        "license": "MIT",
        "summary": "Synthetic app that reads tasks",
        "requires": {"tasks": {"operations": ["list_tasks"], "enabled_by": "use_tasks"}},
        "config_schema": {
            "type": "object",
            "properties": {"use_tasks": {"type": "boolean", "default": True}},
        },
        "resources": [
            {
                "key": "workflow.plan",
                "kind": "workflow",
                "workflow_id": "example-plan",
                "definition": {
                    "name": "Plan",
                    "steps": [
                        {
                            "name": "plan",
                            "type": "run",
                            # The tool the app's agent reads tasks with, or its own tools.
                            "objective": {
                                "$eval": "integrations.tasks.tools.list_tasks "
                                "if integrations.tasks else 'own tools'"
                            },
                        }
                    ],
                },
            }
        ],
    }


def _bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *manifests: dict[str, Any]) -> None:
    found = dict(_SHIPPED)
    for manifest in manifests:
        directory = tmp_path / f"bundle-{manifest['id']}"
        directory.mkdir()
        (directory / "cognis-package.json").write_text(json.dumps(manifest))
        found[manifest["id"]] = load_package_dir(directory)
    for module in (manifest_module, service_module):
        monkeypatch.setattr(module, "bundled_packages", lambda: found)


async def _configure(env: Any, package_id: str, config: dict[str, Any], **extra: Any) -> Any:
    service = _service(env, Recorder())
    plan = await service.create_plan(
        OWNER,
        PackagePlanRequest.model_validate(
            {"package_id": package_id, "action": "configure", "config": config, **extra}
        ),
    )
    result = await service.apply_plan(OWNER, plan.plan_id, plan.plan_hash)
    assert result.status == "applied", result
    return plan, result


async def _tools(env: Any) -> str:
    async with env.factory() as db:
        row = await db.get(WorkflowRow, "example-plan")
    assert row is not None
    return row.definition["steps"][0]["objective"]


@BACKENDS
async def test_an_app_uses_the_one_integration_that_fits(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bundle(tmp_path, monkeypatch, _manifest(), _app())
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        # Without a connection the app runs with its agent's own tools, and says so.
        plan, first = await _configure(env, APP, {})
        assert await _tools(env) == "own tools"
        assert any("No connection of yours provides tasks" in w for w in plan.warnings)

        _, tasks = await _configure(env, "test.example-tasks", _integration_config())
        detail = await _service(env, Recorder()).get_package(OWNER, APP)
        assert [c.configuration_id for c in detail.integration_choices["tasks"]] == [
            tasks.configuration_id
        ]
        assert (
            detail.config_schema["properties"]["integrations"]["properties"]["tasks"]["x-cognis"]
            == "integration"
        )

        # The next plan picks it and keeps the choice in the setup's config.
        plan, _ = await _configure(env, APP, {}, configuration_id=first.configuration_id)
        assert await _tools(env) == "mcp-server:example-tasks:find"
        assert plan.config["integrations"] == {"tasks": tasks.configuration_id}

        # Turned off, the app does not need it.
        await _configure(env, APP, {"use_tasks": False}, configuration_id=first.configuration_id)
        assert await _tools(env) == "own tools"


@BACKENDS
async def test_two_fitting_integrations_need_a_choice_and_a_gone_one_is_reported(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A second service that provides tasks too.
    work = _manifest()
    work["id"] = "test.example-work"
    work["resources"] = [{**work["resources"][0], "name": "work-tasks"}]
    _bundle(tmp_path, monkeypatch, _manifest(), work, _app())
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        service = _service(env, Recorder())
        _, one = await _configure(env, "test.example-tasks", _integration_config())
        # Only the MCP server: the bot account of the first setup is enough.
        _, two = await _configure(env, "test.example-work", _integration_config())
        request = {"package_id": APP, "action": "configure", "config": {}}
        with pytest.raises(PackageError) as refused:
            await service.create_plan(OWNER, PackagePlanRequest.model_validate(request))
        assert refused.value.code == "integration_ambiguous"
        assert sorted(refused.value.details["candidates"]) == sorted(
            [one.configuration_id, two.configuration_id]
        )

        _, app = await _configure(env, APP, {"integrations": {"tasks": two.configuration_id}})
        assert await _tools(env) == "mcp-server:work-tasks:find"

        # The chosen connection removed: the app's health says so.
        remove = await service.create_plan(
            OWNER,
            PackagePlanRequest.model_validate(
                {
                    "package_id": "test.example-work",
                    "action": "remove",
                    "configuration_id": two.configuration_id,
                }
            ),
        )
        removed = await service.apply_plan(OWNER, remove.plan_id, remove.plan_hash)
        assert removed.status == "applied"
        health = await service.get_configuration(OWNER, app.configuration_id)
        assert "requirement_missing" in {issue.code for issue in health.health.issues}
