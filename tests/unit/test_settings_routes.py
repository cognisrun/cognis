from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import cognis.api.routes.settings as settings_routes
from cognis.api.app import create_app
from cognis.api.routes.settings import _validate_llm_provider_payload
from cognis.core.events import EventType
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.models import Agent, PackageConfigurationRow, PackageVersionRow, User
from cognis.store.queries import (
    AUTO_RECAP_ENABLED_STATE_KEY,
    create_agent,
    create_conversation,
    create_project,
    create_user,
    get_user_ui_state,
    upsert_user_ui_state,
)
from cognis.tools.builtin.dashboard_dock import build_dashboard_dock_tool_handlers
from cognis.tools.registry import ToolExecutionContext


def _create_test_client(monkeypatch: object, tmp_path: Path) -> TestClient:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))  # type: ignore[attr-defined]
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")  # type: ignore[attr-defined]
    return TestClient(create_app())


def _auth_headers(app: object, *, email: str, role: str = "user") -> dict[str, str]:
    token = app.state.auth_provider.sign_access_token(email, email.split("@")[0].title(), role)  # type: ignore[attr-defined]
    return {"Authorization": f"Bearer {token}"}


async def _seed_user(app: object, *, email: str = "user@example.com", role: str = "user") -> None:
    async with app.state.session_factory() as session:  # type: ignore[attr-defined]
        await create_user(
            session,
            email=email,
            name=email.split("@")[0].title(),
            password_hash=app.state.password_hasher.hash("password123"),  # type: ignore[attr-defined]
            role=role,
        )
        await session.commit()


async def _seed_dock_targets(
    app: object, owner: str, agents: list[str], apps: list[str], *, package: str = "example.app"
) -> None:
    """Seed agents and setups; ``example.app`` declares an app, ``example.tools`` does not."""
    at = datetime(2026, 12, 1, tzinfo=UTC)
    async with app.state.session_factory() as session:  # type: ignore[attr-defined]
        for package_id, manifest in (
            ("example.app", {"id": "example.app", "app": {"entry": "home"}}),
            ("example.tools", {"id": "example.tools"}),
        ):
            await session.merge(
                PackageVersionRow(
                    package_id=package_id,
                    version="1.0.0",
                    source="instance",
                    manifest=manifest,
                    content_hash="0" * 64,
                    created_at=at,
                )
            )
        for agent_id in agents:
            await create_agent(session, agent_id=agent_id, owner_email=owner, name=agent_id)
        for configuration_id in apps:
            session.add(
                PackageConfigurationRow(
                    configuration_id=configuration_id,
                    package_id=package,
                    package_version="1.0.0",
                    owner_email=owner,
                    title=configuration_id,
                    config={},
                    status="active",
                    created_at=at,
                    updated_at=at,
                )
            )
        await session.commit()


async def _set_role(app: object, email: str, role: str) -> None:
    async with app.state.session_factory() as session:  # type: ignore[attr-defined]
        user = await session.get(User, email)
        user.role = role
        await session.commit()


async def _store_user_preferences_state(app: object, value: dict[str, object]) -> None:
    async with app.state.session_factory() as session:  # type: ignore[attr-defined]
        await upsert_user_ui_state(
            session,
            "user@example.com",
            settings_routes.USER_PREFERENCES_STATE_KEY,
            value,
        )
        await session.commit()


async def _auto_recap_enabled_at(app: object) -> object:
    async with app.state.session_factory() as session:  # type: ignore[attr-defined]
        row = await get_user_ui_state(session, "user@example.com", AUTO_RECAP_ENABLED_STATE_KEY)
        return row.updated_at if row else None


def test_validate_llm_provider_payload_accepts_chatgpt_direct_codex() -> None:
    _validate_llm_provider_payload(
        "controller",
        {"preset": "chatgpt", "codex_transport": "direct"},
    )


def test_validate_llm_provider_payload_accepts_controller_anthropic_subscription() -> None:
    _validate_llm_provider_payload(
        "controller",
        {
            "preset": "anthropic",
            "auth_config": {"mode": "oauth", "provider": "anthropic_subscription"},
        },
    )


def test_validate_llm_provider_payload_rejects_executor_anthropic_subscription() -> None:
    with pytest.raises(HTTPException) as exc_info:
        _validate_llm_provider_payload(
            "executor",
            {
                "preset": "anthropic",
                "auth_config": {"mode": "oauth", "provider": "anthropic_subscription"},
            },
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail["code"] == "validation_error"


def test_validate_llm_provider_payload_rejects_unknown_codex_transport() -> None:
    with pytest.raises(HTTPException) as exc_info:
        _validate_llm_provider_payload(
            "controller",
            {"preset": "chatgpt", "codex_transport": "websocket"},
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail["code"] == "validation_error"


def test_validate_llm_provider_payload_rejects_direct_codex_for_non_chatgpt() -> None:
    with pytest.raises(HTTPException) as exc_info:
        _validate_llm_provider_payload(
            "controller",
            {"preset": "openai", "codex_transport": "direct"},
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail["code"] == "validation_error"


def test_validate_llm_provider_payload_accepts_message_projection_policy() -> None:
    _validate_llm_provider_payload(
        "controller",
        {"preset": "openai_compatible", "message_projection_policy": "anthropic_messages"},
    )


def test_validate_llm_provider_payload_rejects_unknown_message_projection_policy() -> None:
    with pytest.raises(HTTPException) as exc_info:
        _validate_llm_provider_payload(
            "controller",
            {"preset": "openai_compatible", "message_projection_policy": "surprising"},
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail["code"] == "validation_error"


def test_user_preferences_default_and_update(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")

        default_response = client.get("/api/v1/user-preferences", headers=headers)
        assert default_response.status_code == 200
        assert default_response.json()["display"]["dashboard_workspace_windows"] is True
        assert default_response.json()["display"]["pinned_agents_collapsed"] is True
        assert default_response.json()["display"]["pinned_agents_order_by_activity"] is True
        assert default_response.json()["display"]["conversation_sidebar_sections"] is True
        assert default_response.json()["display"]["conversation_sidebar_dense"] is False
        assert default_response.json()["display"]["conversation_project_badge"] == "name"
        assert default_response.json()["chat"] == {
            "enter_to_send": True,
            "adapt_tts": False,
            "show_thinking_blocks": False,
            "group_tool_calls": True,
            "keep_assistant_messages_separate": False,
            "show_internal_tool_calls": False,
            "auto_recap": True,
        }
        assert default_response.json()["notifications"] == {"include_content": True}
        assert (
            client.put(
                "/api/v1/user-preferences",
                headers=headers,
                json={"chat": {"auto_recap": False}},
            ).status_code
            == 200
        )
        assert (
            client.get("/api/v1/user-preferences", headers=headers).json()["chat"]["auto_recap"]
            is False
        )

        payload = {
            "display": {
                "theme": "system",
                "theme_family": "classic",
                "language": "cs-CZ",
                "dashboard_workspace_windows": True,
                "pinned_agents_collapsed": False,
                "pinned_agents_order_by_activity": False,
                "conversation_sidebar_sections": False,
                "conversation_sidebar_dense": True,
                "conversation_project_badge": "name",
                "keymap": "standard",
                "dock_pins": [],
                "dismissed_notices": {},
            },
            "chat": {
                "enter_to_send": False,
                "adapt_tts": True,
                "show_thinking_blocks": True,
                "group_tool_calls": True,
                "keep_assistant_messages_separate": True,
                "show_internal_tool_calls": True,
                "auto_recap": True,
            },
            "notifications": {"include_content": False},
        }
        update_response = client.put("/api/v1/user-preferences", headers=headers, json=payload)
        assert update_response.status_code == 200
        assert update_response.json() == payload

        persisted_response = client.get("/api/v1/user-preferences", headers=headers)
        assert persisted_response.status_code == 200
        assert persisted_response.json() == payload
        enabled_at = client.portal.call(_auto_recap_enabled_at, client.app)
        assert enabled_at is not None
        payload["display"]["theme"] = "light"
        assert (
            client.put("/api/v1/user-preferences", headers=headers, json=payload).status_code == 200
        )
        assert client.portal.call(_auto_recap_enabled_at, client.app) == enabled_at


def test_user_preferences_reject_invalid_language(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")

        response = client.put(
            "/api/v1/user-preferences",
            headers=headers,
            json={
                "display": {"theme": "system", "language": "../bad"},
                "chat": {
                    "enter_to_send": True,
                    "show_thinking_blocks": True,
                    "group_tool_calls": True,
                    "show_internal_tool_calls": False,
                },
            },
        )

        assert response.status_code == 422


def test_user_preferences_adds_default_for_legacy_persisted_state(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        client.portal.call(
            _store_user_preferences_state,
            client.app,
            {
                "display": {"theme": "dark", "language": "en"},
                "chat": {
                    "show_thinking_blocks": True,
                    "group_tool_calls": True,
                    "show_internal_tool_calls": False,
                },
            },
        )

        response = client.get(
            "/api/v1/user-preferences",
            headers=_auth_headers(client.app, email="user@example.com"),
        )

        assert response.status_code == 200
        assert response.json()["display"]["theme_family"] == "porcelain"
        assert response.json()["display"]["theme"] == "dark"
        assert response.json()["display"]["dashboard_workspace_windows"] is True
        assert response.json()["display"]["pinned_agents_collapsed"] is True
        assert response.json()["display"]["pinned_agents_order_by_activity"] is True
        assert response.json()["display"]["conversation_sidebar_sections"] is True
        assert response.json()["display"]["conversation_sidebar_dense"] is False
        assert response.json()["chat"]["enter_to_send"] is True
        assert response.json()["chat"]["keep_assistant_messages_separate"] is False


def test_user_theme_families_round_trip_and_reject_unknown(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")
        payload = client.get("/api/v1/user-preferences", headers=headers).json()
        assert payload["display"]["theme_family"] == "porcelain"
        for family in ["porcelain", "classic", "gruvbox", "paper"]:
            for mode in ["light", "dark", "system"]:
                payload["display"].update(theme_family=family, theme=mode)
                response = client.put("/api/v1/user-preferences", headers=headers, json=payload)
                assert response.status_code == 200
                assert response.json() == payload
                assert client.get("/api/v1/user-preferences", headers=headers).json() == payload
        invalid = {**payload, "display": {**payload["display"], "theme_family": "future-family"}}
        assert (
            client.put("/api/v1/user-preferences", headers=headers, json=invalid).status_code == 422
        )
        assert client.get("/api/v1/user-preferences", headers=headers).json() == payload


@pytest.mark.parametrize("family", ["future-family", None, 42, {}])
def test_user_preferences_normalizes_only_invalid_persisted_family(
    monkeypatch: object, tmp_path: Path, family: object
) -> None:
    async def read_stored(app: object) -> object:
        async with app.state.session_factory() as session:  # type: ignore[attr-defined]
            row = await get_user_ui_state(
                session, "user@example.com", settings_routes.USER_PREFERENCES_STATE_KEY
            )
            assert row is not None
            return row.value

    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")
        original = client.get("/api/v1/user-preferences", headers=headers).json()
        original["display"].update(theme_family=family, theme="dark", language="cs-CZ")
        original["chat"].update(enter_to_send=False, auto_recap=False)
        original["notifications"]["include_content"] = False
        client.portal.call(_store_user_preferences_state, client.app, original)
        expected = {**original, "display": {**original["display"], "theme_family": "porcelain"}}
        response = client.get("/api/v1/user-preferences", headers=headers)
        assert response.status_code == 200
        assert response.json() == expected
        assert client.portal.call(read_stored, client.app) == original
        # The PUT path reads previous state too; an unknown stored family must
        # not prevent a validated update or reset unrelated preferences.
        expected["display"]["theme_family"] = "porcelain"
        assert (
            client.put("/api/v1/user-preferences", headers=headers, json=expected).json()
            == expected
        )
        # Neither an empty set of dismissed notices nor the standard keymap is stored, so a replica
        # of the previous release, which rejects keys it does not know, can still read the row
        # during a rolling upgrade.
        stored = client.portal.call(read_stored, client.app)
        omitted = {"dismissed_notices": {}, "keymap": "standard"}
        assert not omitted.keys() & stored["display"].keys()
        assert {**stored, "display": {**stored["display"], **omitted}} == expected


def test_user_preferences_legacy_display_preserves_family_only(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        headers = _auth_headers(client.app, email="user@example.com")
        url = "/api/v1/user-preferences"
        legacy = {"display": {"theme": "dark", "language": "cs-CZ"}}
        # A first legacy save still initializes the new default.
        assert (
            client.put(url, headers=headers, json=legacy).json()["display"]["theme_family"]
            == "porcelain"
        )
        assert (
            client.put(
                url, headers=headers, json={"display": {"theme_family": "paper", "language": "en"}}
            ).status_code
            == 200
        )
        result = client.put(url, headers=headers, json=legacy)
        assert result.status_code == 200
        assert result.json()["display"]["theme_family"] == "paper"
        assert result.json()["display"]["theme"] == "dark"
        assert result.json()["display"]["language"] == "cs-CZ"
        # An explicitly supplied empty display is also a legacy display body;
        # only the new key is retained, not a generic partial merge.
        result = client.put(url, headers=headers, json={"display": {}})
        assert result.json()["display"]["theme_family"] == "paper"
        assert result.json()["display"]["theme"] == "system"
        assert result.json()["display"]["language"] == "auto"
        for family in ["classic", "porcelain"]:
            result = client.put(url, headers=headers, json={"display": {"theme_family": family}})
            assert result.json()["display"]["theme_family"] == family
            # Explicit Classic remains an intentional valid choice, even if
            # it was saved while Classic was the product default.
            assert (
                client.put(url, headers=headers, json=legacy).json()["display"]["theme_family"]
                == family
            )
        assert (
            client.put(
                url, headers=headers, json={"display": {"theme_family": "future-family"}}
            ).status_code
            == 422
        )
        assert client.get(url, headers=headers).json()["display"]["theme_family"] == "porcelain"
        # Deliberate default request (no display field) retains existing reset semantics.
        client.put(url, headers=headers, json={"display": {"theme_family": "paper"}})
        assert (
            client.put(url, headers=headers, json={}).json()["display"]["theme_family"]
            == "porcelain"
        )


def test_dock_pins_shared_by_agent_tool_and_preferences(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        client.portal.call(
            _seed_dock_targets,
            client.app,
            "user@example.com",
            ["alpha", "beta", "gamma"],
            ["pc_notes", "pc_car"],
        )
        headers = _auth_headers(client.app, email="user@example.com")
        url = "/api/v1/user-preferences"
        handler = build_dashboard_dock_tool_handlers(
            client.app.state.user_preferences,
            client.app.state.dock_open_items,
            RuntimeAccessContext(user_email="user@example.com", agent_id="alpha"),
        )["dashboard_dock"]
        # The executor configuration can carry another account; the tool ignores it.
        context = ToolExecutionContext(
            executor_handle=None,  # type: ignore[arg-type]
            runtime_metadata={"user_email": "other@example.com"},
        )
        received: list[dict[str, object]] = []

        async def run(arguments: dict[str, object]) -> dict[str, object]:
            return await handler(arguments, context)

        async def capture(event: object) -> None:
            received.append(dict(event.data))  # type: ignore[attr-defined]

        client.app.state.event_bus.subscribe(EventType.PREFERENCES_CHANGED, capture)

        assert client.portal.call(run, {"action": "list"}) == {"pins": []}
        client.portal.call(run, {"action": "pin", "item": "agent:alpha"})
        client.portal.call(run, {"action": "pin", "item": "app:pc_notes"})
        assert client.portal.call(run, {"action": "pin", "item": "agent:beta", "position": 1}) == {
            "pins": ["agent:alpha", "agent:beta", "app:pc_notes"]
        }
        # Pinning again moves, never duplicates.
        assert client.portal.call(run, {"action": "pin", "item": "agent:alpha", "position": 5}) == {
            "pins": ["agent:beta", "app:pc_notes", "agent:alpha"]
        }
        assert client.get(url, headers=headers).json()["display"]["dock_pins"] == [
            "agent:beta",
            "app:pc_notes",
            "agent:alpha",
        ]
        assert received and received[-1] == {"user_email": "user@example.com"}

        # A page saving an older display object without the key keeps the pins.
        saved = client.put(url, headers=headers, json={"display": {"theme": "dark"}}).json()
        assert saved["display"]["dock_pins"] == ["agent:beta", "app:pc_notes", "agent:alpha"]
        assert client.portal.call(run, {"action": "unpin", "item": "app:pc_notes"}) == {
            "pins": ["agent:beta", "agent:alpha"]
        }
        assert client.portal.call(
            run, {"action": "set", "items": ["app:pc_notes", "agent:beta", "app:pc_notes"]}
        ) == {"pins": ["app:pc_notes", "agent:beta"]}
        with pytest.raises(ValueError, match="agent:<agent_id>"):
            client.portal.call(run, {"action": "pin", "item": "chat:c1"})
        # A chat the person cannot read is refused like any other unknown pin.
        with pytest.raises(ValueError, match="not one of your agents, apps, projects or conv"):
            client.portal.call(run, {"action": "pin", "item": "conversation:c1"})

        # A page that read the preferences before the agent pinned saves another
        # setting with its older pins: the agent's pin stays.
        stale = client.get(url, headers=headers).json()
        client.portal.call(run, {"action": "pin", "item": "agent:gamma"})
        stale["display"]["theme"] = "light"
        saved = client.put(url, headers=headers, json=stale).json()
        assert saved["display"]["theme"] == "light"
        assert saved["display"]["dock_pins"] == ["app:pc_notes", "agent:beta", "agent:gamma"]

        # The page pins and unpins through the same operations as the agent.
        pins_url = f"{url}/dock-pins"
        response = client.post(
            pins_url, headers=headers, json={"action": "pin", "item": "app:pc_car", "position": 0}
        )
        assert response.status_code == 200
        assert response.json()["display"]["dock_pins"] == [
            "app:pc_car",
            "app:pc_notes",
            "agent:beta",
            "agent:gamma",
        ]
        response = client.post(
            pins_url, headers=headers, json={"action": "unpin", "item": "agent:beta"}
        )
        assert response.json()["display"]["dock_pins"] == [
            "app:pc_car",
            "app:pc_notes",
            "agent:gamma",
        ]
        assert (
            client.post(
                pins_url, headers=headers, json={"action": "pin", "item": "task:t1"}
            ).status_code
            == 422
        )
        assert client.portal.call(run, {"action": "list"}) == {
            "pins": ["app:pc_car", "app:pc_notes", "agent:gamma"]
        }


def test_dock_pins_only_name_the_persons_agents_and_apps(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        client.portal.call(partial(_seed_user, client.app, email="other@example.com"))
        client.portal.call(
            _seed_dock_targets, client.app, "user@example.com", ["alpha"], ["pc_notes"]
        )
        client.portal.call(
            _seed_dock_targets, client.app, "other@example.com", ["secret"], ["pc_secret"]
        )
        headers = _auth_headers(client.app, email="user@example.com")
        pins_url = "/api/v1/user-preferences/dock-pins"

        def pin(item: str) -> object:
            return client.post(pins_url, headers=headers, json={"action": "pin", "item": item})

        # Someone else's agent or app reads exactly like one that does not exist.
        foreign = [pin("agent:secret").json(), pin("app:pc_secret").json()]
        missing = [pin("agent:nobody").json(), pin("app:pc_nothing").json()]
        assert [response["error"]["message"] for response in foreign] == [
            "agent:secret is not one of your agents, apps, projects or conversations",
            "app:pc_secret is not one of your agents, apps, projects or conversations",
        ]
        assert [response["error"]["message"] for response in missing] == [
            "agent:nobody is not one of your agents, apps, projects or conversations",
            "app:pc_nothing is not one of your agents, apps, projects or conversations",
        ]
        # A hidden agent of the person's own never shows in the dock, so it cannot be pinned either.
        client.portal.call(_seed_dock_targets, client.app, "user@example.com", ["hidden"], [])

        async def hide() -> None:
            async with client.app.state.session_factory() as session:
                (await session.get(Agent, "hidden")).hidden = True
                await session.commit()

        client.portal.call(hide)
        assert pin("agent:hidden").status_code == 422
        # A setup of a package without an app has no tile either.
        client.portal.call(
            partial(_seed_dock_targets, package="example.tools"),
            client.app,
            "user@example.com",
            [],
            ["pc_tools"],
        )
        assert pin("app:pc_tools").status_code == 422
        assert pin("agent:alpha").status_code == 200
        assert pin("app:pc_notes").json()["display"]["dock_pins"] == ["agent:alpha", "app:pc_notes"]

        # A kept pin whose app went away can still be moved and removed.
        async def remove_app() -> None:
            async with client.app.state.session_factory() as session:
                await session.delete(await session.get(PackageConfigurationRow, "pc_notes"))
                await session.commit()

        client.portal.call(remove_app)
        service = client.app.state.user_preferences
        moved = client.portal.call(service.pin, "user@example.com", "app:pc_notes", 0)
        assert moved.display.dock_pins == ["app:pc_notes", "agent:alpha"]
        kept = client.portal.call(service.unpin, "user@example.com", "app:pc_notes")
        assert kept.display.dock_pins == ["agent:alpha"]


def test_dock_pins_keep_the_persons_projects_in_order(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        client.portal.call(partial(_seed_user, client.app, email="other@example.com"))

        async def seed_projects() -> None:
            async with client.app.state.session_factory() as session:
                await create_project(
                    session, owner_email="user@example.com", name="Mine", project_id="proj_mine"
                )
                await create_project(
                    session,
                    owner_email="other@example.com",
                    name="Theirs",
                    project_id="proj_theirs",
                )
                await session.commit()

        client.portal.call(seed_projects)
        client.portal.call(_seed_dock_targets, client.app, "user@example.com", ["alpha"], [])
        headers = _auth_headers(client.app, email="user@example.com")
        pins_url = "/api/v1/user-preferences/dock-pins"

        def pin(item: str, position: int | None = None) -> object:
            return client.post(
                pins_url,
                headers=headers,
                json={"action": "pin", "item": item, "position": position},
            )

        foreign = pin("project:proj_theirs")
        assert foreign.status_code == 422
        assert foreign.json()["error"]["message"] == (
            "project:proj_theirs is not one of your agents, apps, projects or conversations"
        )
        assert pin("agent:alpha").status_code == 200
        assert pin("project:proj_mine", 0).json()["display"]["dock_pins"] == [
            "project:proj_mine",
            "agent:alpha",
        ]


def test_dock_pins_keep_the_persons_conversations_in_order(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        client.portal.call(partial(_seed_user, client.app, email="other@example.com"))
        client.portal.call(_seed_dock_targets, client.app, "user@example.com", ["alpha"], [])
        client.portal.call(_seed_dock_targets, client.app, "other@example.com", ["beta"], [])

        async def seed_conversations() -> None:
            async with client.app.state.session_factory() as session:
                for owner, agent_id, conversation_id in (
                    ("user@example.com", "alpha", "conv_mine_one"),
                    ("user@example.com", "alpha", "conv_mine_two"),
                    ("other@example.com", "beta", "conv_theirs"),
                ):
                    await create_conversation(
                        session, owner, agent_id, "web", conversation_id=conversation_id
                    )
                await session.commit()

        client.portal.call(seed_conversations)
        headers = _auth_headers(client.app, email="user@example.com")
        pins_url = "/api/v1/user-preferences/dock-pins"

        def pin(item: str, position: int | None = None) -> object:
            return client.post(
                pins_url,
                headers=headers,
                json={"action": "pin", "item": item, "position": position},
            )

        # Someone else's chat is refused exactly like a chat that does not exist.
        foreign, missing = pin("conversation:conv_theirs"), pin("conversation:conv_nothing")
        assert [foreign.status_code, missing.status_code] == [422, 422]
        assert [foreign.json()["error"]["message"], missing.json()["error"]["message"]] == [
            "conversation:conv_theirs is not one of your agents, apps, projects or conversations",
            "conversation:conv_nothing is not one of your agents, apps, projects or conversations",
        ]
        assert pin("agent:alpha").status_code == 200
        assert pin("conversation:conv_mine_one").status_code == 200
        assert pin("conversation:conv_mine_two", 1).json()["display"]["dock_pins"] == [
            "agent:alpha",
            "conversation:conv_mine_two",
            "conversation:conv_mine_one",
        ]
        url = "/api/v1/user-preferences"
        assert client.get(url, headers=headers).json()["display"]["dock_pins"] == [
            "agent:alpha",
            "conversation:conv_mine_two",
            "conversation:conv_mine_one",
        ]


def test_dock_tool_refuses_a_person_who_became_a_viewer(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        client.portal.call(_seed_dock_targets, client.app, "user@example.com", ["alpha"], [])
        handler = build_dashboard_dock_tool_handlers(
            client.app.state.user_preferences,
            client.app.state.dock_open_items,
            RuntimeAccessContext(user_email="user@example.com", agent_id="alpha"),
        )["dashboard_dock"]
        context = ToolExecutionContext(executor_handle=None, runtime_metadata={})  # type: ignore[arg-type]

        async def run(arguments: dict[str, object]) -> dict[str, object]:
            return await handler(arguments, context)

        # The agent's runtime was built while the person could still change things.
        client.portal.call(_set_role, client.app, "user@example.com", "viewer")
        with pytest.raises(PermissionError, match="cannot change its dock"):
            client.portal.call(run, {"action": "pin", "item": "agent:alpha"})
        assert client.portal.call(run, {"action": "list"}) == {"pins": []}


def test_concurrent_first_dock_pins_all_stay(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(_seed_user, client.app)
        service = client.app.state.user_preferences
        items = [f"agent:a{index}" for index in range(6)]
        client.portal.call(
            _seed_dock_targets, client.app, "user@example.com", [f"a{i}" for i in range(6)], []
        )

        async def pin_all() -> list[str]:
            # No preferences row exists yet: every writer starts from the defaults.
            await asyncio.gather(*(service.pin("user@example.com", item) for item in items))
            return await service.dock_pins("user@example.com")

        assert sorted(client.portal.call(pin_all)) == items


def test_setting_metadata_live_update_and_reset(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(lambda: _seed_user(client.app, email="admin@example.com", role="admin"))
        headers = _auth_headers(client.app, email="admin@example.com", role="admin")

        detail = client.get(
            "/api/v1/settings/session.step_timeout_seconds",
            headers=headers,
        )
        assert detail.status_code == 200
        assert detail.json() == {
            "key": "session.step_timeout_seconds",
            "value": 14400,
            "category": "session",
            "section": "session",
            "label": "Step Timeout Seconds",
            "description": (
                "Default wall-clock timeout for a workflow step; "
                "agent execution overrides take precedence."
            ),
            "default_value": 14400,
            "value_type": "integer",
            "options": [],
            "minimum": 1,
            "maximum": None,
            "unit": "seconds",
            "is_overridden": False,
            "apply_scope": "hot",
            "updated_by": None,
            "updated_at": detail.json()["updated_at"],
        }

        updated = client.put(
            "/api/v1/settings/session.step_timeout_seconds",
            headers=headers,
            json={"value": 37},
        )
        assert updated.status_code == 200
        assert updated.json()["is_overridden"] is True
        assert client.app.state.agent_loop.default_step_timeout_seconds == 37

        reset = client.delete(
            "/api/v1/settings/session.step_timeout_seconds",
            headers=headers,
        )
        assert reset.status_code == 200
        assert reset.json()["value"] == 14400
        assert reset.json()["default_value"] == 14400
        assert reset.json()["is_overridden"] is False
        assert client.app.state.agent_loop.default_step_timeout_seconds == 14400

        tool_limit = client.put(
            "/api/v1/settings/session.max_tool_calls_per_turn",
            headers=headers,
            json={"value": 41},
        )
        assert tool_limit.status_code == 200
        assert client.app.state.agent_loop.default_max_tool_calls_per_turn == 41

        tool_limit_reset = client.delete(
            "/api/v1/settings/session.max_tool_calls_per_turn",
            headers=headers,
        )
        assert tool_limit_reset.status_code == 200
        assert client.app.state.agent_loop.default_max_tool_calls_per_turn == 500

        cycle_limit = client.put(
            "/api/v1/settings/session.max_llm_cycles_per_turn",
            headers=headers,
            json={"value": 240},
        )
        assert cycle_limit.status_code == 200
        assert client.app.state.agent_loop.default_max_llm_cycles_per_turn == 240

        excessive_cycle_limit = client.put(
            "/api/v1/settings/session.max_llm_cycles_per_turn",
            headers=headers,
            json={"value": 1001},
        )
        assert excessive_cycle_limit.status_code == 400
        assert client.app.state.agent_loop.default_max_llm_cycles_per_turn == 240

        cycle_limit_reset = client.delete(
            "/api/v1/settings/session.max_llm_cycles_per_turn",
            headers=headers,
        )
        assert cycle_limit_reset.status_code == 200
        assert client.app.state.agent_loop.default_max_llm_cycles_per_turn == 150


def test_settings_list_hides_legacy_noop_settings(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(lambda: _seed_user(client.app, email="admin@example.com", role="admin"))
        headers = _auth_headers(client.app, email="admin@example.com", role="admin")

        response = client.get("/api/v1/settings", headers=headers)
        assert response.status_code == 200
        items = [item for category in response.json() for item in category["items"]]
        keys = {item["key"] for item in items}
        assert "session.max_tool_calls_per_turn" in keys
        assert "session.idle_timeout_seconds" not in keys
        assert "session.max_session_age_seconds" not in keys
        assert "security.max_connections" not in keys

        hidden_detail = client.get(
            "/api/v1/settings/session.idle_timeout_seconds",
            headers=headers,
        )
        assert hidden_detail.status_code == 404


def test_setting_update_restores_previous_value_when_live_apply_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(lambda: _seed_user(client.app, email="admin@example.com", role="admin"))
        headers = _auth_headers(client.app, email="admin@example.com", role="admin")
        original_apply = settings_routes.apply_runtime_setting
        attempts = 0

        async def fail_once(app: object, key: str, value: object) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("apply failed")
            await original_apply(app, key, value)

        monkeypatch.setattr(settings_routes, "apply_runtime_setting", fail_once)
        response = client.put(
            "/api/v1/settings/session.step_timeout_seconds",
            headers=headers,
            json={"value": 99},
        )
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "runtime_apply_failed"

        detail = client.get(
            "/api/v1/settings/session.step_timeout_seconds",
            headers=headers,
        )
        assert detail.status_code == 200
        assert detail.json()["value"] == 14400
        assert client.app.state.agent_loop.default_step_timeout_seconds == 14400


def test_executor_policy_update_is_non_destructive_and_applies_to_next_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        client.portal.call(lambda: _seed_user(client.app, email="admin@example.com", role="admin"))
        headers = _auth_headers(client.app, email="admin@example.com", role="admin")

        async def unexpected_hot_apply(app: object, key: str, value: object) -> None:
            raise AssertionError("next-runtime executor policy must not clean up active executors")

        monkeypatch.setattr(
            settings_routes,
            "apply_runtime_setting",
            unexpected_hot_apply,
        )
        response = client.put(
            "/api/v1/settings/executors.allow_in_process",
            headers=headers,
            json={"value": False},
        )

        assert response.status_code == 200
        assert response.json()["value"] is False
        assert response.json()["apply_scope"] == "next_runtime"
