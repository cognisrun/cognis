"""Memory tools appear in an agent's tool inventory only when its backend is installed."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cognis.api.app import create_app
from cognis.store.queries import create_agent, create_user


def _client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mnemory_url: str) -> TestClient:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    monkeypatch.setenv("COGNIS_MNEMORY_URL", mnemory_url)
    return TestClient(create_app())


def _memory_tool_names(client: TestClient) -> tuple[set[str], set[str]]:
    async def seed() -> None:
        async with client.app.state.session_factory() as session:
            await create_user(
                session,
                email="alice@example.com",
                name="Alice",
                password_hash=client.app.state.password_hasher.hash("password123"),
                role="user",
            )
            await create_agent(
                session,
                agent_id="agent-1",
                owner_email="alice@example.com",
                name="Agent",
                capabilities={"memory_backend": "mnemory"},
            )
            await session.commit()

    client.portal.call(seed)
    token = client.app.state.auth_provider.sign_access_token("alice@example.com", "Alice", "user")
    headers = {"Authorization": f"Bearer {token}"}

    preview = client.post("/api/v1/agents/effective-tools/preview", headers=headers, json={})
    assert preview.status_code == 200, preview.text
    preview_names = {
        tool["name"]
        for tool in preview.json()["configured_state"]["tools"]
        if tool["name"].startswith("memory_")
    }
    listed = client.get("/api/v1/agents/agent-1/tools", headers=headers)
    assert listed.status_code == 200, listed.text
    agent_names = {tool["name"] for tool in listed.json() if tool["name"].startswith("memory_")}
    return preview_names, agent_names


def test_agent_on_an_uninstalled_memory_backend_is_offered_no_memory_tools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _client(monkeypatch, tmp_path, mnemory_url="") as client:
        assert _memory_tool_names(client) == (set(), set())


def test_agent_on_an_installed_memory_backend_is_offered_memory_tools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _client(monkeypatch, tmp_path, mnemory_url="http://mnemory.invalid") as client:
        preview_names, agent_names = _memory_tool_names(client)

    assert "memory_search" in preview_names
    assert "memory_search" in agent_names
