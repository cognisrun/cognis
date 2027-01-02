"""Every agent writer stores the rows it stored before they shared one writer.

``tests/fixtures/agent_write_rows.json`` holds the rows the REST API and
``manage_agents`` stored for the same requests before they were routed through
``cognis.core.agent_writes`` (recorded on the release before that change). Tool-made
agents keep their sparse ``capabilities`` payload: a key they never stored reads as
the model default, so storing every default would change what an agent means when
a default changes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from cognis.api.app import create_app
from cognis.core.agent_management import (
    AgentManagementDependencies,
    handle_agent_management_action,
)
from cognis.store.models import Agent
from cognis.store.queries import create_agent, create_user

FIXTURE = Path(__file__).parent.parent / "fixtures" / "agent_write_rows.json"
OWNER = "owner@example.com"
# Columns whose values are times or the memory provider's outcome, not the request's.
VOLATILE = {"created_at", "updated_at", "sync_metadata"}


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
        for agent_id in ("legacy-api", "legacy-tool"):
            # Stored by an older release: only what it set, the rest reads as defaults.
            await create_agent(
                session,
                agent_id=agent_id,
                owner_email=OWNER,
                name=agent_id,
                capabilities={"guardrails_backend": "intaris"},
                status="draft",
            )
        for agent_id in ("rules-api", "rules-tool"):
            # Other executors for work that serves people the agent is shared with.
            await create_agent(
                session,
                agent_id=agent_id,
                owner_email=OWNER,
                name=agent_id,
                execution={
                    "executor_id": "exec-a",
                    "executor_rules": [{"when": {"audience": ["shared"]}, "executor_id": "exec-b"}],
                },
                status="draft",
            )
        await session.commit()


async def _rows(app: Any) -> dict[str, dict[str, Any]]:
    columns = [c for c in Agent.__table__.columns if c.name not in VOLATILE]
    async with app.state.session_factory() as session:
        result = await session.execute(sa.select(*columns))
        return {
            row.agent_id: json.loads(json.dumps(dict(row._mapping), default=str)) for row in result
        }


def _headers(app: Any) -> dict[str, str]:
    token = app.state.auth_provider.sign_access_token(OWNER, "Owner", "user")
    return {"Authorization": f"Bearer {token}"}


def record(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, dict[str, Any]]:
    """Run the same requests through every writer; the rows after each step."""
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    steps: dict[str, dict[str, Any]] = {}
    with TestClient(create_app()) as client:
        app = client.app
        client.portal.call(_seed, app)
        headers = _headers(app)
        call = client.portal.call

        def tool(arguments: dict[str, Any]) -> None:
            deps = AgentManagementDependencies(
                session_factory=app.state.session_factory,
                event_bus=_Events(),
                memory=app.state.providers.memory,
            )
            deps.assignable_tools = []

            async def run() -> None:
                await handle_agent_management_action(
                    deps=deps,
                    actor_email=OWNER,
                    current_agent_id="manager",
                    arguments=arguments,
                    # A person approved it: an agent's change to an agent needs that.
                    self_mutation_approved=True,
                )

            call(run)

        created = client.post(
            "/api/v1/agents",
            headers=headers,
            json={
                "agent_id": "api-agent",
                "name": "Api agent",
                "description": "Made through the API",
                "capabilities": {"memory_backend": "none"},
                "status": "draft",
            },
        )
        assert created.status_code == 200, created.text
        steps["api_create"] = call(_rows, app)["api-agent"]
        updated = client.put(
            "/api/v1/agents/api-agent",
            headers=headers,
            json={
                "display_name": "API agent",
                "description": "Changed through the API",
                "capabilities": {"memory_backend": "none", "guardrails_backend": "none"},
            },
        )
        assert updated.status_code == 200, updated.text
        steps["api_update"] = call(_rows, app)["api-agent"]

        tool(
            {
                "action": "create",
                "agent_id": "tool-agent",
                "name": "Tool agent",
                "display_name": "The tool agent",
                "description": "Made through manage_agents",
                "intaris_evaluation": "balanced",
            }
        )
        steps["tool_create"] = call(_rows, app)["tool-agent"]
        tool(
            {
                "action": "update",
                "agent_id": "tool-agent",
                "description": "Changed through manage_agents",
                "system_prompt": "Be brief.",
            }
        )
        steps["tool_update"] = call(_rows, app)["tool-agent"]
        tool(
            {
                "action": "settings_update",
                "agent_id": "tool-agent",
                "settings": {"memory_backend": "none", "analytics_enabled": True},
            }
        )
        steps["tool_settings_update"] = call(_rows, app)["tool-agent"]
        tool(
            {
                "action": "settings_update",
                "agent_id": "tool-agent",
                "settings": {"approval_mode": "ask", "escalation_timeout_seconds": 600},
            }
        )
        steps["tool_settings_guardrails"] = call(_rows, app)["tool-agent"]

        legacy = client.put(
            "/api/v1/agents/legacy-api",
            headers=headers,
            json={"display_name": "Legacy", "description": "Kept sparse"},
        )
        assert legacy.status_code == 200, legacy.text
        steps["api_update_legacy"] = call(_rows, app)["legacy-api"]
        tool({"action": "update", "agent_id": "legacy-tool", "description": "Kept sparse"})
        steps["tool_update_legacy"] = call(_rows, app)["legacy-tool"]
        tool(
            {
                "action": "settings_update",
                "agent_id": "legacy-tool",
                "settings": {"auto_profile_selection": {"enabled": False}},
            }
        )
        steps["tool_settings_legacy"] = call(_rows, app)["legacy-tool"]
        tool(
            {
                "action": "settings_update",
                "agent_id": "legacy-tool",
                "settings": {"escalation_timeout_seconds": 300},
            }
        )
        steps["tool_settings_legacy_capability"] = call(_rows, app)["legacy-tool"]

        # A whole ``execution`` that leaves the executor rules out.
        replaced = client.put(
            "/api/v1/agents/rules-api",
            headers=headers,
            json={"execution": {"executor_id": "exec-c"}},
        )
        assert replaced.status_code == 200, replaced.text
        steps["api_execution_without_rules"] = call(_rows, app)["rules-api"]
        # manage_agents takes no whole ``execution``; its execution settings edit the
        # stored one, rules included.
        tool(
            {
                "action": "settings_update",
                "agent_id": "rules-tool",
                "settings": {"auto_profile_selection": {"enabled": False}},
            }
        )
        steps["tool_executor_with_rules"] = call(_rows, app)["rules-tool"]
    return steps


def test_api_and_manage_agents_store_the_rows_they_stored_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    before = json.loads(FIXTURE.read_text())
    # A stored agent without an analytics value reads as analytics off since the
    # analytics-default change; validating its capabilities stores that reading.
    before["tool_settings_legacy_capability"]["capabilities"]["analytics_enabled"] = False
    # A new agent gets the memory backend new agents get on this controller (the
    # built-in notes memory) since Mnemory became optional, not the model default.
    for step in ("tool_create", "tool_update"):
        before[step]["capabilities"]["memory_backend"] = "notes"
        before[step]["capabilities"]["memory_backend_options"] = {"mode": "proactive"}
    # The guardrails preset is a capability since the rules evaluation; a row that
    # stores every capability stores its default too, sparse rows stay sparse.
    for row in before.values():
        if isinstance(row["capabilities"], dict) and "approval_mode" in row["capabilities"]:
            row["capabilities"]["guardrails_preset"] = "balanced"
    # cognis_setup is a new controller tool; rows that list every tool list it too.
    for row in before.values():
        tools = json.dumps(row.get("tools"))
        row["tools"] = json.loads(
            tools.replace(
                '"builtin:change_credential", ',
                '"builtin:change_credential", "builtin:cognis_setup", ',
            )
        )
    assert record(monkeypatch, tmp_path) == before
