from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cognis.api.app import create_app
from cognis.models.config import ModelInfo
from cognis.providers.llm.routing import EMBEDDING_ROUTES
from cognis.store.queries import create_user


def test_compose_empty_admin_credentials_preserve_interactive_setup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from cognis.config import load_config
    from cognis.store.queries import count_users

    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    monkeypatch.setenv("COGNIS_INITIAL_ADMIN_EMAIL", "")
    monkeypatch.setenv("COGNIS_INITIAL_ADMIN_PASSWORD", "")
    config = load_config()
    assert config.initial_admin_email is None
    assert config.initial_admin_password is None
    with TestClient(create_app()) as client:

        async def users() -> int:
            async with client.app.state.session_factory() as session:
                return await count_users(session)

        assert client.portal.call(users) == 0
        assert client.app.state.setup_token_manager is not None
        assert client.get("/api/bootstrap-status").json()["setup_available"] is True


def test_an_instance_without_mnemory_reports_it_not_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    monkeypatch.setenv("COGNIS_MNEMORY_URL", "")
    with TestClient(create_app()) as client:
        app = client.app
        # Notes memory is built in; only Mnemory is missing.
        assert app.state.providers.memory.installed == frozenset({"none", "notes"})

        async def seed() -> None:
            async with app.state.session_factory() as session:
                await create_user(
                    session,
                    email="owner@localhost",
                    name="Owner",
                    password_hash=app.state.password_hasher.hash("test-password"),
                    role="admin",
                )
                await session.commit()

        client.portal.call(seed)
        token = app.state.auth_provider.sign_access_token("owner@localhost", "Owner", "admin")
        owner = {"Authorization": f"Bearer {token}"}

        # Intaris routes resolve; Mnemory routes have no model at all.
        async def resolve(model, *, task_type, explicit_provider_id, acting_user_email):
            if task_type.startswith("mnemory_"):
                raise ValueError("No active model available")
            return task_type, "starter"

        async def info(model, **_kwargs):
            return ModelInfo(model_id=model, supports_embedding=model in EMBEDDING_ROUTES)

        monkeypatch.setattr(app.state.providers.llm, "resolve_model_target", resolve)
        monkeypatch.setattr(app.state.providers.llm, "get_model_info", info)
        readiness = client.get("/api/v1/system/diagnostics", headers=owner).json()["readiness"]
        assert readiness["mnemory_installed"] is False
        assert readiness["mnemory_reachable"] is False
        assert readiness["companion_routes_configured"] is True
        backends = client.get("/api/v1/agents/memory-backends", headers=owner).json()["items"]
        assert [item["id"] for item in backends] == ["none", "notes"]


def test_setup_state_is_readable_on_a_fresh_instance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as client:
        app = client.app

        async def seed() -> None:
            async with app.state.session_factory() as session:
                await create_user(
                    session,
                    email="owner@localhost",
                    name="Owner",
                    password_hash=app.state.password_hasher.hash("test-password"),
                    role="admin",
                )
                await session.commit()

        client.portal.call(seed)
        token = app.state.auth_provider.sign_access_token("owner@localhost", "Owner", "admin")
        response = client.get("/api/v1/setup", headers={"Authorization": f"Bearer {token}"})

        assert response.status_code == 200
        assert response.json()["main_assistant"] is None
        assert response.json()["state"]["status"] == "pending"


def test_onboarding_is_durable_owner_scoped_and_does_not_reset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as client:
        app = client.app

        async def seed() -> None:
            async with app.state.session_factory() as session:
                for email, role in (
                    ("owner@localhost", "admin"),
                    ("other@localhost", "user"),
                    ("viewer@localhost", "viewer"),
                ):
                    await create_user(
                        session,
                        email=email,
                        name=email,
                        password_hash=app.state.password_hasher.hash("test-password"),
                        role=role,
                    )
                await session.commit()

        client.portal.call(seed)

        def headers(email: str, role: str) -> dict[str, str]:
            token = app.state.auth_provider.sign_access_token(email, email, role)
            return {"Authorization": f"Bearer {token}"}

        owner = headers("owner@localhost", "admin")
        other = headers("other@localhost", "user")
        viewer = headers("viewer@localhost", "viewer")
        dismiss = {"action": "dismiss"}
        assert client.get("/api/v1/setup").status_code == 401
        assert client.get("/api/v1/setup", headers=owner).json()["state"]["status"] == "pending"
        assert client.put("/api/v1/setup", headers=viewer, json=dismiss).status_code == 403
        assert client.put("/api/v1/setup", headers=owner, json=dismiss).status_code == 200
        assert client.get("/api/v1/setup", headers=other).json()["state"]["status"] == "pending"
        assert (
            client.put(
                "/api/v1/setup", headers=owner, json={"action": "start", "starters": ["nope"]}
            ).status_code
            == 422
        )
        diagnostics = client.get("/api/v1/system/diagnostics", headers=owner)
        assert diagnostics.status_code == 200
        readiness = diagnostics.json()["readiness"]
        assert readiness["onboarding_pending"] is False
        assert readiness["companion_routes_configured"] is False
        assert readiness["agent_model_configured"] is False
        assert readiness["chat_ready"] is False

    # A fresh app instance represents a different device/controller restart.
    with TestClient(create_app()) as client:
        token = client.app.state.auth_provider.sign_access_token(
            "owner@localhost", "Owner", "admin"
        )
        view = client.get("/api/v1/setup", headers={"Authorization": f"Bearer {token}"}).json()
        assert view["state"]["status"] == "dismissed"
