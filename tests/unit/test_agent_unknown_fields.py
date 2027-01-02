"""Agent settings a newer release stores, kept by this release's agent writes.

During a rolling upgrade a newer replica stores agent settings this release does not
know (here ``permissions.delegation.primary.future_setting``), and the hooks a person
turned off (``tools.hook_opt_outs``) are kept by every agent write. Editing the agent,
through the API or ``manage_agents``, must keep them. (The release before this one was
the first to keep unknown keys; it kept ``directed_by`` that way.)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cognis.api.app import create_app
from cognis.core.agent_management import (
    AgentManagementDependencies,
    handle_agent_management_action,
)
from cognis.store.models import Agent
from cognis.store.queries import create_agent, create_user, update_agent_if_updated_at

OWNER = "owner@example.com"
NEWER = {
    "permissions": {
        "allowed_secrets": [],
        "delegation": {"primary": {"enabled": True, "future_setting": "kept"}},
    },
    "tools": {"opt_in_builtin_tools": ["web_fetch"], "hook_opt_outs": ["system:recall"]},
}


class _Events:
    async def publish(self, event: object) -> None:
        return None


async def _seed(app: Any) -> None:
    async with app.state.session_factory() as session:
        await create_user(
            session,
            email=OWNER,
            name="Owner",
            password_hash=app.state.password_hasher.hash("password123"),
            role="user",
        )
        await create_agent(
            session, agent_id="manager", owner_email=OWNER, name="Manager", status="active"
        )
        for agent_id in ("by-api", "by-tool"):
            await create_agent(
                session,
                agent_id=agent_id,
                owner_email=OWNER,
                name=agent_id,
                status="draft",
                **NEWER,
            )
        await session.commit()


async def _stored(app: Any, agent_id: str) -> tuple[Any, Any]:
    async with app.state.session_factory() as session:
        row = await session.get(Agent, agent_id)
        return row.permissions, row.tools


def test_agent_writes_keep_settings_a_newer_release_stored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as client:
        app = client.app
        client.portal.call(_seed, app)
        token = app.state.auth_provider.sign_access_token(OWNER, "Owner", "user")

        # The settings page of this release sends the settings it knows.
        saved = client.put(
            "/api/v1/agents/by-api",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "permissions": {
                    "allowed_secrets": [],
                    "delegation": {"primary": {"enabled": True, "max_managed_depth": 2}},
                },
                "tools": {"opt_in_builtin_tools": []},
            },
        )
        assert saved.status_code == 200, saved.text
        permissions, tools = client.portal.call(_stored, app, "by-api")
        assert permissions["delegation"]["primary"]["future_setting"] == "kept"
        assert permissions["delegation"]["primary"]["max_managed_depth"] == 2
        assert tools == {"opt_in_builtin_tools": [], "hook_opt_outs": ["system:recall"]}

        deps = AgentManagementDependencies(
            session_factory=app.state.session_factory, event_bus=_Events()
        )
        deps.assignable_tools = []

        async def manage(arguments: dict[str, Any]) -> None:
            await handle_agent_management_action(
                deps=deps,
                actor_email=OWNER,
                current_agent_id="manager",
                arguments={"agent_id": "by-tool", **arguments},
                # A person approved it: an agent's change to an agent needs that.
                self_mutation_approved=True,
            )

        client.portal.call(
            manage,
            {
                "action": "update",
                "delegation": {"primary": {"enabled": True, "max_managed_depth": 2}},
            },
        )
        client.portal.call(manage, {"action": "tools_set", "disabled_tools": ["web_fetch"]})
        permissions, tools = client.portal.call(_stored, app, "by-tool")
        assert permissions["delegation"]["primary"]["future_setting"] == "kept"
        assert permissions["delegation"]["primary"]["max_managed_depth"] == 2
        assert tools["hook_opt_outs"] == ["system:recall"]
        assert tools["disabled_tools"] == ["web_fetch"]

        # A revision-checked write (credential grants, runtime profiles) keeps them too.
        async def revision_checked_write() -> bool:
            async with app.state.session_factory() as session:
                row = await session.get(Agent, "by-api")
                written = await update_agent_if_updated_at(
                    session,
                    "by-api",
                    expected_updated_at=row.updated_at,
                    updates={
                        "permissions": {"allowed_secrets": [], "delegation": {"primary": {}}},
                        "tools": {"opt_in_builtin_tools": ["web_fetch"]},
                    },
                )
                await session.commit()
                return written

        assert client.portal.call(revision_checked_write)
        permissions, tools = client.portal.call(_stored, app, "by-api")
        assert permissions["delegation"]["primary"]["future_setting"] == "kept"
        assert tools == {"opt_in_builtin_tools": ["web_fetch"], "hook_opt_outs": ["system:recall"]}
