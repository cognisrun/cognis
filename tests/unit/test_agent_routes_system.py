from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from cognis.api.app import create_app
from cognis.core.agent_writes import AgentWriteError
from cognis.core.agent_writes import validate_agent_definition as _validate_agent_definition_payload
from cognis.models.agent import AgentDefinition
from cognis.store.queries import create_agent, create_user

INSTALLED = frozenset({"mnemory", "none"})


def _create_test_client(monkeypatch: object, tmp_path: Path) -> TestClient:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))  # type: ignore[attr-defined]
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")  # type: ignore[attr-defined]
    return TestClient(create_app())


def _auth_headers(app: object, *, email: str, role: str = "user") -> dict[str, str]:
    token = app.state.auth_provider.sign_access_token(email, email.split("@")[0].title(), role)  # type: ignore[attr-defined]
    return {"Authorization": f"Bearer {token}"}


async def _seed_user(app: object, email: str = "user@example.com") -> None:
    async with app.state.session_factory() as session:  # type: ignore[attr-defined]
        await create_user(
            session,
            email=email,
            name="User",
            password_hash=app.state.password_hasher.hash("password123"),  # type: ignore[attr-defined]
            role="user",
        )
        await session.commit()


async def _seed_unavailable_backend_agent(app: object) -> None:
    async with app.state.session_factory() as session:  # type: ignore[attr-defined]
        await create_agent(
            session,
            agent_id="future-agent",
            owner_email="user@example.com",
            name="Future Agent",
            capabilities={
                "memory_backend": "future-memory",
                "memory_backend_options": {"future_option": True},
                "guardrails_backend": "intaris",
                "intaris_evaluation": "legacy",
            },
            agent_profiles={
                "specialist": {
                    "profile_id": "specialist",
                    "memory_backend_options": {"profile_option": "kept"},
                }
            },
            status="draft",
        )
        await session.commit()


def test_memory_backend_descriptors_are_authoritative(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")

        response = client.get("/api/v1/agents/memory-backends", headers=headers)

        assert response.status_code == 200
        items = {item["id"]: item for item in response.json()["items"]}
        assert items["none"]["modes"] == []
        assert items["mnemory"]["defaults"] == {"mode": "full_auto"}
        assert [mode["id"] for mode in items["mnemory"]["modes"]] == [
            "full_auto",
            "proactive",
            "on_demand",
        ]


def test_overlapping_applications_keep_their_own_installed_memory_backends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def backend_ids(client: TestClient) -> list[str]:
        response = client.get("/api/v1/agents/memory-backends", headers=headers(client))
        assert response.status_code == 200
        return [item["id"] for item in response.json()["items"]]

    def headers(client: TestClient) -> dict[str, str]:
        return _auth_headers(client.app, email="user@example.com")

    def create_mnemory_agent(client: TestClient) -> int:
        return client.post(
            "/api/v1/agents",
            headers=headers(client),
            json={
                "agent_id": "remembering-agent",
                "name": "Remembering",
                "status": "draft",
                "capabilities": {"memory_backend": "mnemory"},
            },
        ).status_code

    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path / "with-mnemory"))
    monkeypatch.setenv("COGNIS_MNEMORY_URL", "http://127.0.0.1:9")
    with TestClient(create_app()) as with_mnemory:
        with_mnemory.portal.call(_seed_user, with_mnemory.app)
        monkeypatch.setattr(
            with_mnemory.app.state.providers.memory.provider("mnemory"),
            "replace_bootstrap_identity",
            AsyncMock(),
        )

        monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path / "without-mnemory"))
        monkeypatch.setenv("COGNIS_MNEMORY_URL", "")
        with TestClient(create_app()) as without_mnemory:
            without_mnemory.portal.call(_seed_user, without_mnemory.app)

            assert backend_ids(with_mnemory) == ["mnemory", "none", "notes"]
            assert backend_ids(without_mnemory) == ["none", "notes"]
            assert create_mnemory_agent(without_mnemory) == 400
            assert create_mnemory_agent(with_mnemory) == 200

        # The other application's shutdown leaves this one's backends alone.
        assert backend_ids(with_mnemory) == ["mnemory", "none", "notes"]


@pytest.mark.parametrize(
    ("mnemory_url", "configured_default", "expected"),
    [
        # Notes memory is built in, so it is the default unless one is configured.
        ("", "", "notes"),
        ("http://127.0.0.1:9", "", "notes"),
        ("", "none", "none"),
        ("http://127.0.0.1:9", "mnemory", "mnemory"),
    ],
)
def test_new_agent_with_default_capabilities_gets_an_installed_memory_backend(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mnemory_url: str,
    configured_default: str,
    expected: str,
) -> None:
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_MNEMORY_URL", mnemory_url)
    monkeypatch.setenv("COGNIS_DEFAULT_MEMORY_BACKEND", configured_default)
    with TestClient(create_app()) as client:
        client.portal.call(_seed_user, client.app)
        if mnemory_url:
            monkeypatch.setattr(
                client.app.state.providers.memory.provider("mnemory"),
                "replace_bootstrap_identity",
                AsyncMock(),
            )
        headers = _auth_headers(client.app, email="user@example.com")

        for agent_id, capabilities in (
            ("plain-agent", None),
            ("partial-agent", {"analytics_enabled": True}),
        ):
            created = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "agent_id": agent_id,
                    "name": "Plain",
                    "status": "draft",
                    "capabilities": capabilities,
                },
            )
            assert created.status_code == 200, created.text
            stored = AgentDefinition.model_validate(
                client.get(f"/api/v1/agents/{agent_id}", headers=headers).json()
            )
            assert stored.capabilities.memory_backend == expected
            # A new Mnemory agent lets each turn choose how memories are written.
            assert stored.capabilities.memory_backend_options.get("write") == (
                "auto" if expected == "mnemory" else None
            )

        # A partial update that leaves memory out keeps the stored backend.
        updated = client.put(
            "/api/v1/agents/plain-agent",
            headers=headers,
            json={"capabilities": {"analytics_enabled": False}},
        )
        assert updated.status_code == 200, updated.text
        stored = AgentDefinition.model_validate(
            client.get("/api/v1/agents/plain-agent", headers=headers).json()
        )
        assert stored.capabilities.memory_backend == expected
        listing = client.get("/api/v1/agents/memory-backends", headers=headers)
        assert listing.json()["new_agent_default"] == expected

        if mnemory_url and expected != "mnemory":
            # An agent switched to Mnemory gets the settings of a new Mnemory agent.
            switched = client.put(
                "/api/v1/agents/plain-agent",
                headers=headers,
                json={"capabilities": {"memory_backend": "mnemory"}},
            )
            assert switched.status_code == 200, switched.text
            stored = AgentDefinition.model_validate(
                client.get("/api/v1/agents/plain-agent", headers=headers).json()
            )
            assert stored.capabilities.memory_backend == "mnemory"
            assert stored.capabilities.memory_backend_options.get("write") == "auto"


def test_new_unknown_memory_backend_is_rejected_but_existing_value_can_round_trip() -> None:
    payload: dict[str, object] = {
        "agent_id": "future-agent",
        "owner_email": "owner@example.com",
        "name": "Future agent",
        "capabilities": {
            "memory_backend": "future-memory",
            "memory_backend_options": {"future_option": True},
            "guardrails_backend": "intaris",
        },
    }

    with pytest.raises(AgentWriteError, match="Unknown memory_backend 'future-memory'"):
        _validate_agent_definition_payload(payload, installed_memory_backends=INSTALLED)

    definition = _validate_agent_definition_payload(
        payload,
        installed_memory_backends=INSTALLED,
        allowed_unavailable_memory_backend="future-memory",
        allowed_unavailable_memory_options={"future_option": True},
    )
    assert definition.capabilities.memory_backend == "future-memory"
    assert definition.capabilities.memory_backend_options == {"future_option": True}

    changed_payload = {
        **payload,
        "capabilities": {
            "memory_backend": "future-memory",
            "memory_backend_options": {"future_option": False},
            "guardrails_backend": "intaris",
        },
    }
    with pytest.raises(AgentWriteError, match="Unknown memory_backend 'future-memory'"):
        _validate_agent_definition_payload(
            changed_payload,
            installed_memory_backends=INSTALLED,
            allowed_unavailable_memory_backend="future-memory",
            allowed_unavailable_memory_options={"future_option": True},
        )


def test_unavailable_backend_profile_options_are_read_only() -> None:
    payload: dict[str, object] = {
        "agent_id": "future-agent",
        "owner_email": "owner@example.com",
        "name": "Future agent",
        "capabilities": {
            "memory_backend": "future-memory",
            "memory_backend_options": {"future_option": True},
            "guardrails_backend": "intaris",
        },
        "agent_profiles": {
            "specialist": {
                "profile_id": "specialist",
                "memory_backend_options": {"profile_option": "kept"},
            }
        },
    }
    allowed_profiles = {"specialist": {"profile_option": "kept"}}

    definition = _validate_agent_definition_payload(
        payload,
        installed_memory_backends=INSTALLED,
        allowed_unavailable_memory_backend="future-memory",
        allowed_unavailable_memory_options={"future_option": True},
        allowed_unavailable_profile_memory_options=allowed_profiles,
    )
    assert definition.agent_profiles["specialist"].memory_backend_options == {
        "profile_option": "kept"
    }

    changed_payload = {
        **payload,
        "agent_profiles": {
            "specialist": {
                "profile_id": "specialist",
                "memory_backend_options": {"profile_option": "changed"},
            }
        },
    }
    with pytest.raises(AgentWriteError, match="Unknown memory_backend 'future-memory'"):
        _validate_agent_definition_payload(
            changed_payload,
            installed_memory_backends=INSTALLED,
            allowed_unavailable_memory_backend="future-memory",
            allowed_unavailable_memory_options={"future_option": True},
            allowed_unavailable_profile_memory_options=allowed_profiles,
        )

    existing_profiles = payload["agent_profiles"]
    assert isinstance(existing_profiles, dict)
    added_payload = {
        **payload,
        "agent_profiles": {
            **existing_profiles,
            "new-profile": {
                "profile_id": "new-profile",
                "memory_backend_options": {"new_option": True},
            },
        },
    }
    with pytest.raises(AgentWriteError, match="Unknown memory_backend 'future-memory'"):
        _validate_agent_definition_payload(
            added_payload,
            installed_memory_backends=INSTALLED,
            allowed_unavailable_memory_backend="future-memory",
            allowed_unavailable_memory_options={"future_option": True},
            allowed_unavailable_profile_memory_options=allowed_profiles,
        )


def test_duplicate_preserves_unavailable_backend_fail_closed_configuration(
    monkeypatch: object,
    tmp_path: Path,
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        client.portal.call(_seed_unavailable_backend_agent, client.app)
        headers = _auth_headers(client.app, email="user@example.com")

        response = client.post("/api/v1/agents/future-agent/duplicate", headers=headers)

        assert response.status_code == 200
        body = response.json()
        assert body["capabilities"] == {
            "analytics_enabled": False,
            "memory_backend": "future-memory",
            "memory_backend_options": {"future_option": True},
            "guardrails_backend": "intaris",
            "minimum_outcome": None,
            "maximum_outcome": None,
            "intaris_evaluation": "legacy",
            "guardrails_preset": "balanced",
            "approval_mode": "ask",
            "escalation_timeout_seconds": None,
        }
        assert body["agent_profiles"]["specialist"]["memory_backend_options"] == {
            "profile_option": "kept"
        }


@pytest.mark.parametrize("backend", ["none", "intaris"])
def test_analytics_agent_api_create_update_roundtrip(monkeypatch, tmp_path, backend) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")
        monkeypatch.setattr(
            client.app.state.providers.memory.provider("mnemory"),
            "replace_bootstrap_identity",
            AsyncMock(),
        )
        payload = {
            "agent_id": "analytics-agent",
            "name": "Analytics",
            "status": "draft",
            "capabilities": {
                "memory_backend": "none",
                "guardrails_backend": backend,
                "analytics_enabled": False,
            },
        }
        created = client.post("/api/v1/agents", headers=headers, json=payload)
        assert created.status_code == 200, created.text
        assert created.json()["capabilities"]["analytics_enabled"] is False
        assert (
            client.get("/api/v1/agents/analytics-agent", headers=headers).json()["capabilities"][
                "analytics_enabled"
            ]
            is False
        )
        payload["capabilities"]["analytics_enabled"] = True
        updated = client.put("/api/v1/agents/analytics-agent", headers=headers, json=payload)
        assert updated.status_code == 200, updated.text
        assert updated.json()["capabilities"]["analytics_enabled"] is True
        payload["capabilities"]["analytics_enabled"] = "false"
        rejected = client.put("/api/v1/agents/analytics-agent", headers=headers, json=payload)
        assert rejected.status_code in {400, 422}


@pytest.mark.parametrize("capabilities", [None, {"memory_backend": "none"}])
def test_new_agent_starts_without_analytics(monkeypatch, tmp_path, capabilities) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")
        monkeypatch.setattr(
            client.app.state.providers.memory.provider("mnemory"),
            "replace_bootstrap_identity",
            AsyncMock(),
        )
        payload = {"agent_id": "new-agent", "name": "New", "capabilities": capabilities}
        created = client.post("/api/v1/agents", headers=headers, json=payload)
        assert created.status_code == 200, created.text
        loaded = client.get("/api/v1/agents/new-agent", headers=headers).json()
        assert loaded["capabilities"]["analytics_enabled"] is False

        copied = client.post("/api/v1/agents/system:implement/duplicate", headers=headers)
        assert copied.status_code == 200, copied.text
        assert copied.json()["capabilities"]["analytics_enabled"] is False


@pytest.mark.parametrize("stored", [None, {}, {"guardrails_backend": "none"}])
def test_agent_stored_without_analytics_value_records_no_analytics(
    monkeypatch, tmp_path, stored
) -> None:
    async def seed(app) -> None:
        async with app.state.session_factory() as session:
            await create_agent(
                session,
                agent_id="stored-agent",
                owner_email="user@example.com",
                name="Stored",
                capabilities=stored,
                status="draft",
            )
            await session.commit()

    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        client.portal.call(seed, client.app)
        headers = _auth_headers(client.app, email="user@example.com")
        url = "/api/v1/agents/stored-agent"

        loaded = AgentDefinition.model_validate(client.get(url, headers=headers).json())
        assert loaded.capabilities.analytics_enabled is False
        copied = client.post(f"{url}/duplicate", headers=headers)
        assert copied.json()["capabilities"]["analytics_enabled"] is False
        updated = client.put(
            url, headers=headers, json={"capabilities": {"memory_backend": "none"}}
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["capabilities"]["analytics_enabled"] is False


def test_partial_capabilities_update_keeps_analytics_off(monkeypatch, tmp_path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")
        monkeypatch.setattr(
            client.app.state.providers.memory.provider("mnemory"),
            "replace_bootstrap_identity",
            AsyncMock(),
        )
        client.post("/api/v1/agents", headers=headers, json={"agent_id": "a1", "name": "A"})
        updated = client.put(
            "/api/v1/agents/a1",
            headers=headers,
            json={"capabilities": {"memory_backend": "none"}},
        )
        assert updated.json()["capabilities"]["analytics_enabled"] is False


def test_system_agent_detail_includes_default_skills(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")

        response = client.get("/api/v1/agents/system:implement", headers=headers)

        assert response.status_code == 200
        body = response.json()
        assert body["skills"] == {
            "items": [
                {"skill_id": "cognis-coding", "enabled": True, "auto_load_instructions": True}
            ]
        }
        assert "skills" in body["editable_fields"]


def test_system_agent_update_accepts_skill_overrides(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")

        update = client.put(
            "/api/v1/agents/system:implement",
            headers=headers,
            json={
                "skills": {
                    "items": [{"skill_id": "cognis-task-manager", "enabled": True}],
                }
            },
        )

        assert update.status_code == 200
        body = update.json()
        assert body["has_overrides"] is True
        assert body["skills"] == {"items": [{"skill_id": "cognis-task-manager", "enabled": True}]}

        detail = client.get("/api/v1/agents/system:implement", headers=headers)
        assert detail.status_code == 200
        assert detail.json()["skills"] == {
            "items": [{"skill_id": "cognis-task-manager", "enabled": True}]
        }


def test_system_agent_update_accepts_runtime_profile_overrides(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")
        profiles = {
            "junior": {
                "profile_id": "junior",
                "description": "Bounded routine implementation.",
                "model": "test-model",
                "reasoning_effort": "low",
                "agent_switchable": True,
                "enabled": True,
            },
            "senior": {
                "profile_id": "senior",
                "description": "Complex high-risk implementation.",
                "model": "test-model",
                "reasoning_effort": "high",
                "agent_switchable": True,
                "enabled": True,
            },
        }

        update = client.put(
            "/api/v1/agents/system:implement",
            headers=headers,
            json={
                "agent_profiles": profiles,
                "default_agent_profile_id": "junior",
            },
        )

        assert update.status_code == 200
        body = update.json()
        # Responses are normalized: quick-switch settings default when omitted.
        quick_switch_defaults = {
            "quick_switch": False,
            "quick_switch_color": "neutral",
            "quick_switch_index": 0,
        }
        normalized_profiles = {
            profile_id: {**profile, **quick_switch_defaults}
            for profile_id, profile in profiles.items()
        }
        assert body["agent_profiles"] == normalized_profiles
        assert body["default_agent_profile_id"] == "junior"
        assert body["has_overrides"] is True

        partial = client.put(
            "/api/v1/agents/system:implement",
            headers=headers,
            json={"llm_config": {"reasoning_effort": "medium"}},
        )
        assert partial.status_code == 200
        assert partial.json()["agent_profiles"] == normalized_profiles
        assert partial.json()["default_agent_profile_id"] == "junior"

        disabled = client.post(
            "/api/v1/agents/system:implement/disable",
            headers=headers,
        )
        assert disabled.status_code == 200
        enabled = client.post(
            "/api/v1/agents/system:implement/enable",
            headers=headers,
        )
        assert enabled.status_code == 200
        assert enabled.json()["agent_profiles"] == normalized_profiles
        assert enabled.json()["default_agent_profile_id"] == "junior"

        detail = client.get("/api/v1/agents/system:implement", headers=headers)
        assert detail.status_code == 200
        assert detail.json()["agent_profiles"] == normalized_profiles
        assert detail.json()["default_agent_profile_id"] == "junior"


def test_system_agent_update_rejects_invalid_runtime_profile_key(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")

        update = client.put(
            "/api/v1/agents/system:implement",
            headers=headers,
            json={
                "agent_profiles": {
                    "bad/id": {
                        "description": "Invalid profile key.",
                        "agent_switchable": True,
                    }
                },
                "default_agent_profile_id": "bad/id",
            },
        )

        assert update.status_code == 400
        assert update.json()["error"]["code"] == "validation_error"


def test_reset_system_agent_overrides_restores_default_skills(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")

        update = client.put(
            "/api/v1/agents/system:implement",
            headers=headers,
            json={
                "skills": {
                    "items": [{"skill_id": "cognis-task-manager", "enabled": True}],
                }
            },
        )
        assert update.status_code == 200

        reset = client.post("/api/v1/agents/system:implement/reset-overrides", headers=headers)

        assert reset.status_code == 200
        assert reset.json() == {"ok": True}

        detail = client.get("/api/v1/agents/system:implement", headers=headers)
        assert detail.status_code == 200
        assert detail.json()["skills"] == {
            "items": [
                {"skill_id": "cognis-coding", "enabled": True, "auto_load_instructions": True}
            ]
        }


def test_partial_system_agent_override_updates_preserve_existing_fields(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")

        first = client.put(
            "/api/v1/agents/system:implement",
            headers=headers,
            json={
                "skills": {
                    "items": [{"skill_id": "cognis-task-manager", "enabled": True}],
                }
            },
        )
        assert first.status_code == 200

        second = client.put(
            "/api/v1/agents/system:implement",
            headers=headers,
            json={"llm_config": {"reasoning_effort": "high"}},
        )

        assert second.status_code == 200
        body = second.json()
        assert body["skills"] == {"items": [{"skill_id": "cognis-task-manager", "enabled": True}]}
        assert body["llm_config"]["reasoning_effort"] == "high"


def test_system_agent_update_accepts_tool_and_permission_overrides(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")

        update = client.put(
            "/api/v1/agents/system:implement",
            headers=headers,
            json={
                "tools": {
                    "delegation_tools": True,
                    "disabled_mcp_servers": ["local_mcp:mcp-arr"],
                    "disabled_tools": ["mcp:mcp-arr:arr_status"],
                },
                "permissions": {
                    "tool_permissions": {
                        "mcp:mcp-arr:arr_search_all": "allow",
                    },
                    "can_delegate": True,
                    "max_delegation_depth": 3,
                },
            },
        )

        assert update.status_code == 200
        body = update.json()
        assert body["has_overrides"] is True
        assert body["tools"]["disabled_mcp_servers"] == ["local_mcp:mcp-arr"]
        assert body["tools"]["disabled_tools"] == ["mcp:mcp-arr:arr_status"]
        assert body["permissions"]["tool_permissions"] == {"mcp:mcp-arr:arr_search_all": "allow"}

        detail = client.get("/api/v1/agents/system:implement", headers=headers)
        assert detail.status_code == 200
        assert detail.json()["tools"]["disabled_mcp_servers"] == ["local_mcp:mcp-arr"]
        assert detail.json()["permissions"]["tool_permissions"] == {
            "mcp:mcp-arr:arr_search_all": "allow"
        }
