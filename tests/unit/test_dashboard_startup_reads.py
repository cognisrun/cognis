from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from cognis.api.app import create_app
from cognis.store.queries import create_agent, create_conversation, create_user

OWNER = "owner@example.com"
OTHER = "other@example.com"
BATCH = "/api/v1/dashboard/startup-reads"


def _headers(client: TestClient, email: str) -> dict[str, str]:
    token = client.app.state.auth_provider.sign_access_token(email, "User", "user")  # type: ignore[attr-defined]
    return {"Authorization": f"Bearer {token}"}


def _items(text: str) -> dict[str, Any]:
    items = [json.loads(line) for line in text.splitlines()]
    by_path = {item["path"]: item for item in items}
    assert len(by_path) == len(items)
    return by_path


def _stable(value: Any, first: Any, second: Any) -> Any:
    """``value`` without the fields that differ between two identical reads (clocks, revisions)."""
    if isinstance(first, dict) and isinstance(second, dict) and isinstance(value, dict):
        assert value.keys() == first.keys()
        return {
            key: _stable(value[key], first[key], second.get(key))
            for key in first
            if first[key] == second.get(key) or isinstance(first[key], dict)
        }
    return value


def _seed(client: TestClient) -> tuple[str, str]:
    app: Any = client.app

    async def run() -> tuple[str, str]:
        async with app.state.session_factory() as session:
            for email in (OWNER, OTHER):
                await create_user(session, email=email, name=email, password_hash="unused")
            await create_agent(
                session, agent_id="agent-owner", owner_email=OWNER, name="Owner", status="active"
            )
            await create_agent(
                session, agent_id="agent-other", owner_email=OTHER, name="Other", status="active"
            )
            mine = await create_conversation(session, OWNER, "agent-owner", "web", title="Mine")
            theirs = await create_conversation(session, OTHER, "agent-other", "web", title="Theirs")
            await session.commit()
            return mine.conversation_id, theirs.conversation_id

    return client.portal.call(run)


def test_each_item_answers_exactly_like_its_own_read(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as client:
        mine, theirs = _seed(client)
        headers = _headers(client, OWNER)
        paths = [
            f"/api/v1/conversations/{mine}",
            f"/api/v1/conversations/{mine}/sessions?limit=5",
            f"/api/v1/conversations/{theirs}",
            f"/api/v1/conversations/{theirs}/sessions?limit=5",
            "/api/v1/agents/agent-owner",
            "/api/v1/agents/agent-other",
            "/api/v1/agents",
        ]

        response = client.post(BATCH, headers=headers, json={"paths": paths})

        assert response.status_code == 200, response.text
        assert response.headers["content-encoding"] == "gzip"
        by_path = _items(response.text)
        assert sorted(by_path) == sorted(paths)
        for path, item in by_path.items():
            own = client.get(path, headers=headers)
            assert item["status"] == own.status_code, path
            if own.status_code == 200:
                again = client.get(path, headers=headers).json()
                assert _stable(item["body"], own.json(), again) == _stable(
                    own.json(), own.json(), again
                ), path
            else:
                assert "body" not in item, path
        assert by_path[f"/api/v1/conversations/{mine}"]["body"]["title"] == "Mine"
        # Another person's conversation and agent: the status of the route, and nothing of theirs.
        assert by_path[f"/api/v1/conversations/{theirs}"]["status"] in {403, 404}
        assert by_path["/api/v1/agents/agent-other"]["status"] in {403, 404}
        assert "Theirs" not in response.text
        assert "agent-other" not in [
            agent["agent_id"] for agent in by_path["/api/v1/agents"]["body"]["items"]
        ]


def test_paths_outside_the_read_list_are_not_run(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as client:
        mine, _ = _seed(client)
        paths = [
            "/api/v1/users",
            f"/api/v1/conversations/../users/{OTHER}",
            f"/api/v1/conversations/%2e%2e/users/{OTHER}",
            f"https://example.org/api/v1/conversations/{mine}",
            "/api/auth/me",
        ]

        response = client.post(BATCH, headers=_headers(client, OWNER), json={"paths": paths})

        assert response.status_code == 200, response.text
        assert _items(response.text) == {path: {"path": path, "status": 400} for path in paths}


def test_the_batch_needs_a_signed_in_caller(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as client:
        mine, _ = _seed(client)

        response = client.post(BATCH, json={"paths": [f"/api/v1/conversations/{mine}"]})

        assert response.status_code == 401
