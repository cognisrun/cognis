"""The Google Workspace recipe: Google's MCP servers, the person's own client, one sign-in."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest

from cognis.api.package_models import PackagePlanRequest
from cognis.core.mcp_oauth import MCPOAuthService
from cognis.core.packages.planner import PackageError
from tests.unit.package_env import OWNER, package_env
from tests.unit.test_package_integration_apply import LAPTOP, Recorder, _seed, _servers, _service

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
PACKAGE = "cognis.google-workspace"
CLIENT = "123456-abc.apps.googleusercontent.com"
DEFAULT = {"google-gmail", "google-calendar", "google-drive", "google-tasks", "google-people"}


def _oauth(tmp_path: Path, public_base_url: str) -> MCPOAuthService:
    key_path = tmp_path / "oauth.key"
    key_path.write_bytes(base64.urlsafe_b64encode(b"7" * 32))
    return MCPOAuthService(
        session_factory=None, key_path=str(key_path), public_base_url=public_base_url
    )


async def _configure(env: Any, recorder: Recorder, **config: Any) -> Any:
    service = _service(env, recorder)
    plan = await service.create_plan(
        OWNER,
        PackagePlanRequest.model_validate(
            {
                "package_id": PACKAGE,
                "action": "configure",
                "config": {"client_id": CLIENT, "client_secret": "tok", **config},
            }
        ),
    )
    result = await service.apply_plan(OWNER, plan.plan_id, plan.plan_hash)
    assert result.status == "applied", result
    return result


@BACKENDS
async def test_a_public_instance_signs_in_once_for_every_google_server(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        oauth = _oauth(tmp_path, "https://cognis.example.org")
        oauth._session_factory = env.factory
        recorder = Recorder(oauth)
        detail = await _service(env, recorder).get_package(OWNER, PACKAGE)
        assert detail.kind == "integration"
        assert detail.sign_in is not None and detail.sign_in.client_type == "web"

        result = await _configure(env, recorder)
        servers = {row.name: row for row in await _servers(env)}
        assert set(servers) == DEFAULT
        assert {row.host for row in servers.values()} == {"controller"}
        auths = [row.auth_config for row in servers.values()]
        # One sign-in: the same group and client, and every server asks for every scope.
        assert {a["authorization_group"] for a in auths} == {f"{result.configuration_id}:google"}
        assert {a["client_id"] for a in auths} == {CLIENT}
        assert {a["client_secret_ref"] for a in auths} == {"$credential:tok.token"}
        assert {tuple(a["scopes"]) for a in auths} == {tuple(auths[0]["scopes"])}
        scopes = set(auths[0]["scopes"])
        assert "https://www.googleapis.com/auth/gmail.modify" in scopes
        assert "https://www.googleapis.com/auth/contacts.readonly" in scopes
        assert not any("documents" in scope for scope in scopes)
        assert {a["callback_mode"] for a in auths} == {"controller_public"}
        assert {a["send_resource_indicator"] for a in auths} == {False}
        assert servers["google-people"].url == "https://people.googleapis.com/mcp/v1"
        assert servers["google-gmail"].url == "https://gmailmcp.googleapis.com/mcp/v1self"

        # Apps find the capabilities it provides.
        offered = await _service(env, recorder).integration_offers(OWNER)
        assert set(offered[0].serves) == {"email", "calendar", "drive", "tasks", "contacts"}


@BACKENDS
async def test_a_private_instance_signs_in_through_the_persons_computer(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        recorder = Recorder(_oauth(tmp_path, "http://cognis.lan:8080"))
        detail = await _service(env, recorder).get_package(OWNER, PACKAGE)
        assert detail.sign_in is not None and detail.sign_in.client_type == "desktop"

        await _configure(env, recorder, sign_in_executor=LAPTOP, docs=True)
        servers = {row.name: row for row in await _servers(env)}
        assert set(servers) == DEFAULT | {"google-docs"}
        assert {
            (row.auth_config["callback_mode"], row.auth_config["oauth_executor_id"])
            for row in servers.values()
        } == {("executor_loopback", LAPTOP)}
        assert (
            "https://www.googleapis.com/auth/documents"
            in servers["google-gmail"].auth_config["scopes"]
        )


@BACKENDS
async def test_without_a_computer_the_person_pastes_the_address_back(
    tmp_path: Path, backend: str
) -> None:
    async with package_env(tmp_path, backend) as env:
        await _seed(env)
        recorder = Recorder(_oauth(tmp_path, "http://cognis.lan:8080"))
        await _configure(env, recorder)
        assert {
            (row.auth_config["callback_mode"], row.auth_config.get("oauth_executor_id"))
            for row in await _servers(env)
        } == {("loopback_manual", None)}

        # Another person's executor cannot receive the sign-in.
        with pytest.raises(PackageError) as refused:
            await _configure(env, recorder, sign_in_executor="exec-other")
        assert refused.value.code == "resource_invalid"
