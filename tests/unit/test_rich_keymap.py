from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cognis.api.app import create_app
from cognis.models.deliverable import RichPayloadValidationError, normalize_rich_payload
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.queries import create_user
from cognis.tools.builtin.app_keymap import build_app_keymap_tool_handlers
from cognis.tools.registry import ToolExecutionContext

OWNER = "alice@example.com"


def _payload(shortcuts: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "title": "Tasks",
        "params": {"view": {"type": "enum", "options": ["open", "done"], "default": "open"}},
        "actions": {
            "archive": {
                "label": "Archive",
                "workflow": {"steps": [{"name": "archive", "type": "run", "prompt": "Archive."}]},
            }
        },
        "pages": [
            {"id": "main", "title": "Main", "blocks": [{"type": "markdown", "content": "Hi"}]},
            {"id": "later", "title": "Later", "blocks": [{"type": "markdown", "content": "Later"}]},
        ],
        "shortcuts": shortcuts,
    }


def _normalize(shortcuts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    try:
        normalized, _ = normalize_rich_payload(_payload(shortcuts))
    except RichPayloadValidationError as exc:
        raise ValueError(exc.expected) from exc
    assert normalized is not None
    return normalized["shortcuts"]


def test_a_document_binds_free_keys_to_its_pages_params_and_actions() -> None:
    assert _normalize(
        [
            {"key": "p", "label": "Later", "page": "later"},
            {"key": "1", "label": "Done ones", "param": "view", "value": "done"},
            {"key": "b", "label": "Archive", "run": "archive"},
            {"key": "e", "label": "Archive", "run": "archive", "override": True},
        ]
    ) == [
        {"key": "p", "label": "Later", "page": "later"},
        {"key": "1", "label": "Done ones", "param": "view", "value": "done"},
        {"key": "b", "label": "Archive", "run": "archive"},
        {"key": "e", "label": "Archive", "run": "archive", "override": True},
    ]


@pytest.mark.parametrize(
    ("shortcut", "message"),
    [
        ({"key": "e", "label": "Archive", "run": "archive"}, "set override: true"),
        ({"key": "h", "label": "Archive", "run": "archive"}, "standard or Vim key"),
        ({"key": "Ctrl+s", "label": "Save", "run": "archive"}, "reserved"),
        ({"key": "m", "label": "Archive", "run": "archive"}, "set override: true"),
        ({"key": "⌘K", "label": "Find", "page": "later", "override": True}, "Spotlight"),
        ({"key": "Cmd+K", "label": "Find", "page": "later", "override": True}, "Spotlight"),
        ({"key": "ctrl+k", "label": "Find", "page": "later", "override": True}, "Spotlight"),
        ({"key": "Ctrl+Shift+K", "label": "New", "run": "archive"}, "quick composer"),
        ({"key": "Meta+f", "label": "Find", "page": "later", "override": True}, "find"),
        (
            {"key": "Ctrl+`", "label": "Dock", "page": "later", "override": True},
            "the window switcher",
        ),
        (
            {"key": "Ctrl+Shift+Tab", "label": "Back", "page": "later", "override": True},
            "the window switcher",
        ),
        ({"key": "?", "label": "Help", "page": "later", "override": True}, "reserved"),
        ({"key": "Escape", "label": "Close", "page": "later", "override": True}, "reserved"),
        ({"key": "b", "label": "Missing", "run": "missing"}, "declared action"),
        ({"key": "b", "label": "Missing", "page": "missing"}, "declared page"),
        ({"key": "b", "label": "Missing", "slot": "done"}, "declared by an item list"),
        ({"key": "b", "label": "Missing", "param": "view", "value": "all"}, "param's options"),
        ({"key": "b", "label": "Two", "page": "later", "run": "archive"}, "exactly one"),
    ],
)
def test_shortcuts_with_unknown_targets_or_taken_keys_are_rejected(
    shortcut: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _normalize([shortcut])


def test_two_shortcuts_on_one_key_are_rejected() -> None:
    with pytest.raises(ValueError, match="unique: b"):
        _normalize(
            [
                {"key": "b", "label": "Archive", "run": "archive"},
                {"key": "b", "label": "Later", "page": "later"},
            ]
        )


def test_an_agent_switches_its_persons_app_keys_to_vim(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as client:

        async def seed() -> None:
            async with client.app.state.session_factory() as session:
                await create_user(session, email=OWNER, name="Alice", password_hash="unused")
                await session.commit()

        client.portal.call(seed)
        handler = build_app_keymap_tool_handlers(
            client.app.state.user_preferences,
            RuntimeAccessContext(user_email=OWNER, agent_id="agent-a"),
        )["app_keymap"]
        context = ToolExecutionContext(executor_handle=None, runtime_metadata={})  # type: ignore[arg-type]

        def run(arguments: dict[str, object]) -> dict[str, object]:
            async def call() -> dict[str, object]:
                return await handler(arguments, context)

            return client.portal.call(call)

        assert run({"action": "get"}) == {"keymap": "standard"}
        assert run({"action": "set", "keymap": "vim"}) == {"keymap": "vim"}
        token = client.app.state.auth_provider.sign_access_token(OWNER, "Alice", "user")
        response = client.get(
            "/api/v1/user-preferences", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.json()["display"]["keymap"] == "vim"
        with pytest.raises(ValueError, match="standard or vim"):
            run({"action": "set", "keymap": "emacs"})
