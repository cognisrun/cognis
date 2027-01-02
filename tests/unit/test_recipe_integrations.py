"""The bundled integrations other than Google: each one sets up what its guide promises."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from cognis.api.package_models import PackagePlanRequest
from cognis.store.models import ChannelAccountRow
from tests.unit.package_env import ATLAS, OWNER, package_env
from tests.unit.test_package_integration_apply import Recorder, _seed, _servers, _service
from tests.unit.test_recipe_google_workspace import _oauth

pytestmark = pytest.mark.asyncio


async def _configure(env: Any, recorder: Recorder, package_id: str, **config: Any) -> Any:
    service = _service(env, recorder)
    plan = await service.create_plan(
        OWNER,
        PackagePlanRequest.model_validate(
            {"package_id": package_id, "action": "configure", "config": config}
        ),
    )
    result = await service.apply_plan(OWNER, plan.plan_id, plan.plan_hash)
    assert result.status == "applied", result
    offers = {offer.configuration_id: offer for offer in await service.integration_offers(OWNER)}
    return offers[result.configuration_id]


@pytest.mark.parametrize(
    ("base_url", "mode"),
    [("https://cognis.example.org", "controller_public"), ("http://cognis.lan", "loopback_manual")],
)
async def test_sign_in_services_register_themselves_and_sign_in_the_instances_way(
    tmp_path: Path, base_url: str, mode: str
) -> None:
    async with package_env(tmp_path, "sqlite") as env:
        await _seed(env)
        recorder = Recorder(_oauth(tmp_path, base_url))
        notion = await _configure(env, recorder, "cognis.notion")
        linear = await _configure(env, recorder, "cognis.linear")
        todoist = await _configure(env, recorder, "cognis.todoist")
        servers = {row.name: row for row in await _servers(env)}
        assert {
            name: (
                row.url,
                row.host,
                row.auth_config["callback_mode"],
                row.auth_config.get("client_id"),
            )
            for name, row in servers.items()
        } == {
            "notion": ("https://mcp.notion.com/mcp", "controller", mode, None),
            "linear": ("https://mcp.linear.app/mcp", "controller", mode, None),
            "todoist": ("https://ai.todoist.net/mcp", "controller", mode, None),
        }
        assert set(notion.serves) == {"docs"}
        assert set(linear.serves) == {"issues"}
        assert set(todoist.serves) == {"tasks"}


async def test_github_uses_the_persons_token(tmp_path: Path) -> None:
    async with package_env(tmp_path, "sqlite") as env:
        await _seed(env)
        github = await _configure(env, Recorder(), "cognis.github", token="tok")
        (server,) = await _servers(env)
        assert (server.url, server.host) == ("https://api.githubcopilot.com/mcp/", "controller")
        assert server.headers == {"Authorization": "Bearer $credential:tok.token"}
        assert set(github.serves) == {"issues", "code_hosting"}


async def test_chat_channels_make_an_account_for_the_persons_agent(tmp_path: Path) -> None:
    async with package_env(tmp_path, "sqlite") as env:
        await _seed(env)
        recorder = Recorder()
        await _configure(env, recorder, "cognis.telegram", agent_id=ATLAS, bot_token="bot")
        started = [account_id for kind, account_id in recorder.channels if kind == "restart"]
        async with env.factory() as db:
            accounts = {
                row.channel_type: row
                for row in await db.scalars(
                    sa.select(ChannelAccountRow).where(ChannelAccountRow.account_id.in_(started))
                )
            }
        assert accounts["telegram"].credential_refs == {"bot_token": "$credential:bot.token"}
        assert {row.agent_id for row in accounts.values()} == {ATLAS}
        assert {row.dm_policy for row in accounts.values()} == {"pairing"}
        assert sorted(kind for kind, _ in recorder.channels) == ["restart"]
