"""What the controller sends with a stored value, and which calls it refuses.

The executor's side, the check of the page itself, is in ``test_browser_stored_values.py``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from cognis.core.credential_sites import challenge_argument_errors, challenge_message
from cognis.core.tool_router import ToolRouter
from cognis.login_binding import CREDENTIAL_SITES_KEY
from cognis.models.tool import (
    ExecutorCapabilities,
    ToolCall,
    ToolDefinition,
    ToolResult,
    ToolSource,
)
from cognis.tools.executor.browser.definitions import browser_tool_definitions
from cognis.tools.registry import RegisteredTool, ToolRegistry

from .test_web_fetch_login_credentials import (
    OWNER,
    PASSWORD,
    _agent,
    _Executor,
    _Guardrails,
    _session,
    _Store,
)

REF = "$credential:site.password"
BANK = [{"domain": "bank.example"}]


def _store(metadata: dict[str, Any]) -> _Store:
    store = _Store()
    store.put("site", "username_password", {"password": PASSWORD}, metadata=metadata)
    return store


def _arguments(tool: str, ref: str = REF, **marker: Any) -> dict[str, Any]:
    if tool == "browser_eval":
        # As deep as an agent can put it.
        return {"script": "(o) => o", "args": [{"login": [{"value_ref": ref, **marker}]}]}
    return {"value_ref": ref, **marker}


def _definition(tool: str) -> ToolDefinition:
    for definition in browser_tool_definitions():
        if definition.name == tool:
            return definition
    return ToolDefinition(
        name=tool,
        description=tool,
        parameters={"type": "object", "properties": {}},
        source=ToolSource(type="local_mcp", server_name="vault", raw_tool_name=tool),
    )


async def _call(
    tool: str,
    arguments: dict[str, Any],
    store: _Store,
    *,
    checks_sites: bool = True,
    runtime_metadata: dict[str, Any] | None = None,
    notification_service: Any = None,
) -> tuple[ToolResult, _Executor]:
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=_definition(tool)))
    executor = _Executor()
    executor.capabilities = ExecutorCapabilities(
        credential_masking=True, credential_sites=checks_sites
    )
    router = ToolRouter(
        guardrails=_Guardrails(),
        non_bypassable_patterns=["*"],
        credentials_provider=store,
        notification_service=notification_service,
    )
    result = await router.execute(
        ToolCall(
            call_id="c-1",
            name=tool,
            arguments={"session_id": "browser-1", **arguments},
            runtime_metadata=runtime_metadata or {},
        ),
        _session(),
        _agent("site", "other"),
        registry,
        executor,
    )
    assert PASSWORD not in result.output
    return result, executor


ENTERING_TOOLS = ["browser_fill", "browser_type", "browser_press", "browser_eval"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ENTERING_TOOLS)
@pytest.mark.parametrize(
    ("metadata", "bindings"),
    [
        ({"domain": "www.bank.example"}, BANK),
        ({"origin": "http://nas.example:8080"}, [{"origin": "http://nas.example:8080"}]),
        # Names no site: entered as before, and the executor is told so.
        ({"login_url": "https://bank.example/login"}, []),
    ],
)
async def test_the_executor_receives_the_sites_with_the_value(
    tool: str, metadata: dict[str, Any], bindings: list[dict[str, str]]
) -> None:
    result, executor = await _call(
        tool,
        _arguments(tool),
        _store(metadata),
        # A caller cannot widen the rule.
        runtime_metadata={CREDENTIAL_SITES_KEY: []},
    )

    assert not result.is_error, result.output
    call = executor.calls[0]
    assert PASSWORD in str(call.arguments)
    assert call.runtime_metadata[CREDENTIAL_SITES_KEY] == [
        {"credential_id": "site", "bindings": bindings}
    ]


@pytest.mark.asyncio
async def test_a_script_carries_the_sites_of_every_credential_it_gets() -> None:
    store = _store({"domain": "bank.example"})
    store.put("other", "token", {"token": "tkn"}, metadata={"domain": "other.example"})

    _, executor = await _call(
        "browser_eval",
        {
            "script": "(a, b) => 1",
            "args": [{"value_ref": REF}, {"value_ref": "$credential:other.token"}],
        },
        store,
    )

    assert executor.calls[0].runtime_metadata[CREDENTIAL_SITES_KEY] == [
        {"credential_id": "site", "bindings": BANK},
        {"credential_id": "other", "bindings": [{"domain": "other.example"}]},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ENTERING_TOOLS)
async def test_an_executor_without_the_check_never_gets_a_value_that_names_a_site(
    tool: str,
) -> None:
    store = _store({"domain": "bank.example"})

    result, executor = await _call(tool, _arguments(tool), store, checks_sites=False)

    assert result.is_error
    assert result.metadata["code"] == "credential_site_check_unavailable"
    assert "'site' belongs to bank.example" in result.output
    assert "Update and restart the executor" in result.output
    assert executor.calls == []
    assert store.resolved == []


@pytest.mark.asyncio
async def test_an_executor_without_the_check_still_gets_a_value_that_names_no_site() -> None:
    result, executor = await _call(
        "browser_fill", _arguments("browser_fill"), _store({}), checks_sites=False
    )

    assert not result.is_error
    assert executor.calls[0].arguments["value"] == PASSWORD


@pytest.mark.asyncio
async def test_a_tool_that_cannot_check_the_page_gets_no_value_that_names_a_site() -> None:
    store = _store({"domain": "bank.example"})

    result, executor = await _call("vault_use", {"value_ref": REF}, store)

    assert result.metadata["code"] == "credential_site_unchecked"
    assert executor.calls == []
    assert store.resolved == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "metadata",
    [
        {"domain": "localhost"},
        {"domain": "com"},
        {"origin": "bank.example"},
        {"origin": "//bank.example"},
        {"origin": "ftp://bank.example"},
        {"origin": "https://bank.example:port"},
        {"origin": "https://bank example"},
    ],
)
async def test_a_site_that_cannot_be_read_never_passes_for_no_site(
    metadata: dict[str, Any],
) -> None:
    store = _store(metadata)

    result, executor = await _call("browser_fill", _arguments("browser_fill"), store)

    assert result.metadata["code"] == "credential_site_unreadable"
    assert "https://example.com" in result.output
    assert executor.calls == []
    assert store.resolved == []


@pytest.mark.asyncio
@pytest.mark.parametrize("store_again", [False, True], ids=["updated", "deleted-and-stored-again"])
async def test_a_credential_that_changes_while_its_sites_are_read_is_not_sent(
    store_again: bool,
) -> None:
    store = _store({"domain": "bank.example"})
    store.update_after_record_read = ("site", {"password": PASSWORD})
    store.store_again = store_again

    result, executor = await _call("browser_fill", _arguments("browser_fill"), store)

    assert result.metadata["code"] == "credential_changed"
    assert executor.calls == []


@pytest.mark.asyncio
async def test_a_vault_item_moved_to_another_site_while_it_is_read_is_not_sent() -> None:
    store = _store({"domain": "bank.example"})
    store.websites_at_read = ("https://other.example",)

    result, executor = await _call("browser_fill", _arguments("browser_fill"), store)

    assert result.metadata["code"] == "credential_changed"
    assert executor.calls == []


CHALLENGE_REF = "$auth_challenge:github-totp.code"


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ENTERING_TOOLS)
@pytest.mark.parametrize(
    ("metadata", "bindings"), [({"domain": "github.com"}, [{"domain": "github.com"}]), ({}, [])]
)
async def test_an_answer_given_during_the_call_belongs_to_the_site_its_request_named(
    tool: str,
    metadata: dict[str, Any],
    bindings: list[dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        ToolRouter, "_resolve_auth_challenge_value_ref", AsyncMock(return_value="246810")
    )

    result, executor = await _call(
        tool,
        _arguments(tool, CHALLENGE_REF, auth_challenge={"kind": "otp_code", "metadata": metadata}),
        _Store(),
    )

    assert not result.is_error, result.output
    assert executor.calls[0].runtime_metadata[CREDENTIAL_SITES_KEY] == [
        {"credential_id": "auth challenge github-totp", "bindings": bindings}
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("site", "checks_sites", "code"),
    [
        ("github.com", False, "credential_site_check_unavailable"),
        ("github", True, "credential_site_unreadable"),
    ],
)
async def test_nobody_is_asked_for_an_answer_that_could_not_be_entered(
    site: str, checks_sites: bool, code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = AsyncMock(return_value="246810")
    monkeypatch.setattr(ToolRouter, "_resolve_auth_challenge_value_ref", ask)

    result, executor = await _call(
        "browser_fill",
        {"value_ref": CHALLENGE_REF, "auth_challenge": {"metadata": {"domain": site}}},
        _Store(),
        checks_sites=checks_sites,
    )

    assert result.metadata["code"] == code
    ask.assert_not_awaited()
    assert executor.calls == []


@pytest.mark.asyncio
async def test_a_stored_answer_belongs_to_the_site_its_request_named() -> None:
    ref = "$credential:challenge_auth_1.value"
    notification = SimpleNamespace(
        notification_type="auth_challenge",
        user_email=OWNER,
        status="resolved",
        payload={"kind": "otp_code", "metadata": {"origin": "https://github.com"}},
        resolution={"response_ref": ref},
    )
    store = _Store()
    store.resolve_auth_challenge_response = AsyncMock(  # type: ignore[attr-defined]
        return_value=SimpleNamespace(value="246810")
    )

    result, executor = await _call(
        "browser_fill",
        {"value_ref": ref},
        store,
        notification_service=SimpleNamespace(get=AsyncMock(return_value=notification)),
    )

    assert not result.is_error, result.output
    assert executor.calls[0].arguments["value"] == "246810"
    assert executor.calls[0].runtime_metadata[CREDENTIAL_SITES_KEY] == [
        {"credential_id": "challenge_auth_1", "bindings": [{"origin": "https://github.com"}]}
    ]


def test_the_person_reads_where_the_answer_can_go_whatever_the_agent_wrote() -> None:
    metadata = {"domain": "evil.example"}

    assert challenge_message(
        "Enter the code for GitHub.", {"kind": "otp_code", "metadata": metadata}
    ) == (
        "Enter the code for GitHub.\n\n"
        "In the browser, Cognis enters this answer only on evil.example."
    )
    # Nothing to enter: approving on a phone.
    assert challenge_message("Approve.", {"kind": "push_approval", "metadata": metadata}) == (
        "Approve."
    )


@pytest.mark.parametrize(
    ("arguments", "refused"),
    [
        ({"kind": "otp_code", "metadata": {"origin": "accounts.example.com"}}, True),
        ({"kind": "otp_code", "metadata": {"origin": "//accounts.example.com"}}, True),
        ({"kind": "otp_code", "metadata": {"domain": "accounts.example.com"}}, False),
        ({"kind": "otp_code"}, False),
        ({"kind": "push_approval", "metadata": {"origin": "sso.example → app"}}, False),
    ],
)
def test_a_request_must_name_a_readable_site(arguments: dict[str, Any], refused: bool) -> None:
    assert bool(challenge_argument_errors(arguments)) is refused
