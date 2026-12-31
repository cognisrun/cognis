"""HTTP contract of Claude Code providers and the executors that run them."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cognis.api.app import create_app
from cognis.store.queries import create_user

PROVIDER = {
    "provider_id": "claude",
    "display_name": "Claude Code",
    "location": "executor",
    "config": {
        "preset": "claude_code",
        "credential_kind": "subscription_token",
        "auth_config": {"mode": "secret", "secret_name": "claude-test-token"},
        "executor_labels": {"zone": "lab"},
    },
}


def test_claude_code_provider_over_http(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'cognis.db'}")
    with TestClient(create_app()) as client:
        app = client.app

        async def seed() -> None:
            async with app.state.session_factory() as session:  # type: ignore[attr-defined]
                for email, role in (
                    ("admin@example.com", "admin"),
                    ("bob@example.com", "user"),
                    ("eve@example.com", "viewer"),
                ):
                    await create_user(
                        session, email=email, name=role, password_hash="hash", role=role
                    )
                await session.commit()
            await app.state.providers.secrets.set_secret(  # type: ignore[attr-defined]
                "claude-test-token", "synthetic-token", "admin@example.com", scope="user"
            )

        client.portal.call(seed)  # type: ignore[union-attr]
        admin, bob, eve = (
            {
                "Authorization": "Bearer "
                + app.state.auth_provider.sign_access_token(email, role, role)  # type: ignore[attr-defined]
            }
            for email, role in (
                ("admin@example.com", "admin"),
                ("bob@example.com", "user"),
                ("eve@example.com", "viewer"),
            )
        )
        executor = {
            "executor_id": "lab-1",
            "name": "Lab",
            "executor_type": "websocket",
            "shared": True,
            "labels": {"zone": "lab"},
            "enabled_tools": [],
            "config": {"harness_runtime": {"idle_seconds": 5}},
        }
        refused = client.post("/api/v1/executors", json=executor, headers=admin)
        assert refused.status_code == 400
        assert "idle_seconds" in refused.text
        executor["config"] = {"harness_runtime": {"idle_seconds": 900, "max_sessions": 4}}
        created = client.post("/api/v1/executors", json=executor, headers=admin)
        assert created.status_code == 201, created.text
        assert created.json()["harnesses"][0] == {
            "harness": "claude_code",
            "supported": False,
            "state": "unusable",
            "version": None,
            "code": "executor_offline",
            "message": "The executor is not connected. Start it and check its connection.",
            "can_retry": False,
            "shared_provider_message": None,
        }
        update = {"config": {"harness_runtime": {"claude_code_path": "/opt/claude"}}}
        updated = client.put("/api/v1/executors/lab-1", json=update, headers=admin)
        assert updated.json()["config"]["harness_runtime"] == {"claude_code_path": "/opt/claude"}

        preview = client.post(
            "/api/v1/llm-providers/discover-models-preview",
            json={"preset": "claude_code", "location": "executor"},
            headers=bob,
        )
        models = preview.json()["models"]
        assert models and all(model["context_owner"] == "harness" for model in models)
        assert preview.json()["default_model"] in {model["model_id"] for model in models}

        saved = client.post("/api/v1/llm-providers", json=PROVIDER, headers=admin)
        assert saved.status_code == 200, saved.text
        route = "/api/v1/llm-providers/claude"
        assert client.post(f"{route}/harness/prepare", headers=eve).status_code == 403
        prepared = client.post(f"{route}/harness/prepare", headers=admin)
        assert prepared.json() == {"provider_id": "claude", "executor_ids": []}
        assert client.post(f"{route}/harness/prepare", headers=bob).status_code == 404

        tested = client.post(f"{route}/test", headers=admin).json()
        assert (tested["ok"], tested["model_called"]) == (False, False)
        assert tested["error_detail"] == created.json()["harnesses"][0]["message"]
