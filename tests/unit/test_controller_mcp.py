"""The controller lists and calls a person's controller-hosted MCP servers itself.

A real MCP server (FastMCP, streamable HTTP) answers over an in-memory ASGI transport;
the test replaces only the destination-checking transport, which cannot reach it. Every
test runs on SQLite and, with ``COGNIS_TEST_POSTGRES_URL``, on PostgreSQL.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from cognis.core import controller_mcp
from cognis.core.executor_rules import with_recorded_audience
from cognis.core.external_managed_policy import (
    ChannelToolGrantError,
    is_personal_account_tool,
    resolve_channel_tool_grant,
)
from cognis.core.mcp_oauth import MCPOAuthError, TokenInjectionResult
from cognis.core.tool_router import ToolRouter
from cognis.mcp_runtime import mcp_tools_to_definitions
from cognis.models.agent import AgentDefinition
from cognis.models.session import SessionModel
from cognis.models.tool import ToolCall, ToolDefinition
from cognis.store import queries
from cognis.store.models import MCPControllerCatalogRow, MCPServerRow
from cognis.tools.registry import RegisteredTool
from tests.unit.package_env import ATLAS, OTHER, OWNER, package_env

pytestmark = pytest.mark.asyncio
BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
TOKEN = "Bearer right-token"


class FakeService:
    """A remote MCP server that needs a bearer token; counts its tools/list calls."""

    def __init__(self) -> None:
        self.listings = 0
        self.calls: list[tuple[str, dict[str, Any]]] = []
        mcp = FastMCP(
            "tasks",
            stateless_http=True,
            json_response=True,
            # The synthetic host name is not localhost.
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )

        @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
        def list_tasks(limit: int = 10) -> str:
            """List open tasks."""
            self.calls.append(("list_tasks", {"limit": limit}))
            return "task-1"

        @mcp.tool()
        def add_task(title: str) -> str:
            """Add a task."""
            self.calls.append(("add_task", {"title": title}))
            return "added"

        self.mcp = mcp
        inner = mcp.streamable_http_app()

        async def app(scope: Any, receive: Any, send: Any) -> None:
            if scope["type"] == "http":
                headers = dict(scope["headers"])
                if headers.get(b"authorization") != TOKEN.encode():
                    await send({"type": "http.response.start", "status": 401, "headers": []})
                    await send({"type": "http.response.body", "body": b""})
                    return
                body = b""
                more = True
                while more:
                    message = await receive()
                    body += message.get("body", b"")
                    more = message.get("more_body", False)
                if b'"tools/list"' in body:
                    self.listings += 1
                sent = False

                async def replay() -> dict[str, Any]:
                    nonlocal sent
                    if sent:
                        return {"type": "http.disconnect"}
                    sent = True
                    return {"type": "http.request", "body": body, "more_body": False}

                await inner(scope, replay, send)
                return
            await inner(scope, receive, send)

        self.app = app

    def transport(self, refused: list[str]) -> httpx.AsyncBaseTransport:
        return httpx.ASGITransport(app=self.app)


@contextlib.asynccontextmanager
async def serving(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeService]:
    service = FakeService()
    monkeypatch.setattr(controller_mcp, "destination_transport", service.transport)
    async with service.mcp.session_manager.run():
        yield service


async def _server(env: Any, *, token: str = TOKEN, owner: str = OWNER) -> MCPServerRow:
    async with env.factory() as db:
        row = MCPServerRow(
            server_id="mcp_tasks",
            name="tasks",
            transport="streamable_http",
            url="https://tasks.example.org/mcp",
            headers={"Authorization": token},
            auth_config={"type": "static_headers"},
            owner_email=owner,
            host="controller",
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return row


async def _inventory(env: Any, acting: str = OWNER) -> list[str]:
    tools = await controller_mcp.inventory_tools(
        env.factory, SimpleNamespace(), owner_email=OWNER, acting_user_email=acting
    )
    return sorted(tool.name for tool in tools)


@BACKENDS
async def test_the_owners_turns_get_the_tools_listed_once_until_the_server_changes(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, backend) as env, serving(monkeypatch) as service:
        await _server(env)

        names = await _inventory(env)
        assert names == ["mcp_tasks__add_task", "mcp_tasks__list_tasks"]
        assert service.listings == 1
        # The stored catalog serves the next turn.
        assert await _inventory(env) == names
        assert service.listings == 1
        # Someone else's turn with the owner's agent gets none of them.
        assert await _inventory(env, acting=OTHER) == []

        # A change of the server lists it again.
        async with env.factory() as db:
            row = await db.get(MCPServerRow, "mcp_tasks")
            assert row is not None
            row.description = "changed"
            row.updated_at = datetime.now(UTC)
            await db.commit()
        assert await _inventory(env) == names
        assert service.listings == 2


@BACKENDS
async def test_work_for_somebody_else_gets_none_of_the_owners_private_tools(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner runs these turns, but they serve a federated person or contacts."""
    async with package_env(tmp_path, backend) as env, serving(monkeypatch) as service:
        row = await _server(env)
        async with env.factory() as db:
            mine = await queries.create_conversation(db, OWNER, ATLAS, "web")
            federated = await queries.create_conversation(db, OWNER, ATLAS, "a2a")
            task = await queries.create_task(
                db, created_by=OWNER, agent_id=ATLAS, title="T", source_type="agent"
            )
            task.result_data = with_recorded_audience({}, {"federated"})
            # A task's step conversation inherits the task's audience.
            step = await queries.create_conversation(
                db, OWNER, ATLAS, "task", context_ref=task.task_id
            )
            await db.commit()
            work = {
                "mine": (mine.conversation_id, None),
                "federated": (federated.conversation_id, None),
                "task": (None, task.task_id),
                "step": (step.conversation_id, None),
            }

        async def offered(name: str) -> list[str]:
            conversation_id, task_id = work[name]
            tools = await controller_mcp.inventory_tools(
                env.factory,
                SimpleNamespace(),
                owner_email=OWNER,
                acting_user_email=OWNER,
                conversation_id=conversation_id,
                task_id=task_id,
            )
            return sorted(tool.name for tool in tools)

        assert await offered("mine") == ["mcp_tasks__add_task", "mcp_tasks__list_tasks"]
        for name in ("federated", "task", "step"):
            assert await offered(name) == [], name
        assert service.listings == 1

        async with env.factory() as db:
            for name, (conversation_id, task_id) in work.items():
                audience = await controller_mcp.serves_only(
                    db, user_email=OWNER, conversation_id=conversation_id, task_id=task_id
                )
                refusal = controller_mcp.controller_dispatch_refusal(
                    row, user_email=OWNER, owner_audience=audience, service_ready=True
                )
                expected = None if name == "mine" else "controller_host_not_owner_audience"
                assert refusal == expected, name


def test_a_federated_turn_never_admits_a_private_hosted_tool() -> None:
    tool = mcp_tools_to_definitions(
        "tasks", [{"name": "list_tasks", "inputSchema": {"type": "object"}}], 30, server_id="x"
    )[0]
    hosted = tool.model_copy(
        update={"source": tool.source.model_copy(update={"host": "controller"})}
    )
    assert not is_personal_account_tool(tool.name, tool)
    assert is_personal_account_tool(hosted.name, hosted)
    # The same boundary refuses it for a managed channel grant.
    with pytest.raises(ChannelToolGrantError):
        resolve_channel_tool_grant([hosted], allowed_tools=[hosted.name])


@BACKENDS
async def test_a_refused_credential_leaves_the_tools_out_with_a_code(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, backend) as env, serving(monkeypatch):
        await _server(env, token="Bearer wrong")
        assert await _inventory(env) == []
        async with env.factory() as db:
            catalog = await db.get(MCPControllerCatalogRow, "mcp_tasks")
        assert catalog is not None
        assert (catalog.tools, catalog.error_code) == ([], "authorization_required")


@BACKENDS
async def test_a_private_or_plain_http_address_is_refused(tmp_path: Path, backend: str) -> None:
    async with package_env(tmp_path, backend) as env:
        server = await _server(env)
        for url in ("https://10.0.0.1/mcp", "http://tasks.example.org/mcp"):
            async with env.factory() as db:
                row = await db.get(MCPServerRow, "mcp_tasks")
                assert row is not None
                row.url = url
                await db.commit()
                await db.refresh(row)
            catalog = await controller_mcp.list_catalog(env.factory, SimpleNamespace(), row)
            assert catalog.error_code == "destination_refused", url
        del server


def _registered(name: str, raw: str) -> RegisteredTool:
    from cognis.models.tool import ToolSource

    return RegisteredTool(
        definition=ToolDefinition(
            name=name,
            description=raw,
            parameters={"type": "object", "properties": {}},
            source=ToolSource(type="local_mcp", server_id="mcp_tasks", raw_tool_name=raw),
        )
    )


def _turn(user: str) -> tuple[SessionModel, AgentDefinition]:
    session = SessionModel(
        session_id="session-a", conversation_id="conv-a", user_email=user, agent_id="agent-a"
    )
    agent = AgentDefinition(agent_id="agent-a", owner_email=OWNER, name="Agent A", tools={})
    return session, agent


@BACKENDS
async def test_the_controller_calls_the_tool_for_its_owner_only(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, backend) as env, serving(monkeypatch) as service:
        await _server(env)
        router = ToolRouter(
            guardrails=SimpleNamespace(),
            session_factory=env.factory,
            mcp_oauth_service=SimpleNamespace(),
        )
        session, agent = _turn(OWNER)
        result = await router._prepare_http_mcp_dispatch(  # noqa: SLF001
            ToolCall(call_id="call_1", name="mcp_tasks__list_tasks", arguments={"limit": 3}),
            registered_tool=_registered("mcp_tasks__list_tasks", "list_tasks"),
            session=session,
            agent=agent,
            executor_id=None,
        )
        assert result is not None
        assert not result.is_error, result.output
        assert "task-1" in str(result.output)
        assert result.metadata is not None
        assert result.metadata["executed_by"] == "controller_mcp"
        assert service.calls == [("list_tasks", {"limit": 3})]

        # Another person's turn never reaches the owner's server, nor an executor.
        session, agent = _turn(OTHER)
        refused = await router._prepare_http_mcp_dispatch(  # noqa: SLF001
            ToolCall(call_id="call_2", name="mcp_tasks__list_tasks", arguments={}),
            registered_tool=_registered("mcp_tasks__list_tasks", "list_tasks"),
            session=session,
            agent=agent,
            executor_id=None,
        )
        assert refused is not None
        assert refused.is_error
        assert refused.metadata is not None
        assert refused.metadata["code"] == "controller_host_not_owner"
        assert service.calls == [("list_tasks", {"limit": 3})]


@BACKENDS
async def test_a_probe_lists_and_never_calls_a_tool(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with package_env(tmp_path, backend) as env, serving(monkeypatch) as service:
        server = await _server(env)
        found = await controller_mcp.probe(env.factory, SimpleNamespace(), server)
        assert found.error_code is None
        assert {item["name"] for item in found.tools} == {"list_tasks", "add_task"}
        assert service.calls == []


class FakeOAuth:
    """The owner's sign-in: a refresh at the issuer, then the token it gave."""

    def __init__(self, *, refresh_error: MCPOAuthError | None = None, signed_in: bool = True):
        self.refreshes: list[dict[str, Any]] = []
        self.refresh_error = refresh_error
        self.signed_in = signed_in

    async def refresh_token_for_server(self, **kwargs: Any) -> bool:
        self.refreshes.append(kwargs)
        if self.refresh_error is not None:
            raise self.refresh_error
        return True

    async def inject_authorization_header(self, **kwargs: Any) -> TokenInjectionResult:
        if not self.signed_in:
            return TokenInjectionResult(headers=kwargs["headers"], authorization_required=True)
        return TokenInjectionResult(headers={**kwargs["headers"], "Authorization": TOKEN})


async def _oauth_server(env: Any) -> MCPServerRow:
    server = await _server(env)
    async with env.factory() as db:
        row = await db.get(MCPServerRow, server.server_id)
        assert row is not None
        row.headers = {}
        row.auth_config = {"type": "oauth2", "client_id": "client-1"}
        await db.commit()
        await db.refresh(row)
        return row


@BACKENDS
@pytest.mark.parametrize(
    ("options", "expected", "listings"),
    [
        # The sign-in renews at the issuer; the listing uses its token.
        ({}, None, 1),
        # A refresh the issuer refuses means signing in again; nothing is listed.
        (
            {"refresh_error": MCPOAuthError("x", authorization_required=True)},
            "authorization_required",
            0,
        ),
        ({"refresh_error": MCPOAuthError("x", retryable=True)}, "sign_in_refresh_failed", 0),
        # No usable token: not renewed, and never listed anonymously.
        ({"signed_in": False}, "authorization_required", 0),
    ],
)
async def test_an_oauth_probe_proves_the_sign_in_at_the_issuer(
    tmp_path: Path,
    backend: str,
    monkeypatch: pytest.MonkeyPatch,
    options: dict[str, Any],
    expected: str | None,
    listings: int,
) -> None:
    oauth = FakeOAuth(**options)
    async with package_env(tmp_path, backend) as env, serving(monkeypatch) as service:
        server = await _oauth_server(env)
        found = await controller_mcp.probe(env.factory, oauth, server)
        assert found.error_code == expected
        assert found.needs_authorization is (expected == "authorization_required")
        renewed = [(OWNER, True)] if options.get("signed_in", True) else []
        assert [(item["user_email"], item["force"]) for item in oauth.refreshes] == renewed
        assert service.listings == listings
        assert service.calls == []


# The router boundary: a controller-hosted call passes the same gates as any tool call.


def _router_registry() -> Any:
    from cognis.tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(_registered("mcp_tasks__add_task", "add_task"))
    return registry


@pytest.mark.parametrize("decision", ["deny", "approve"])
async def test_intaris_decides_a_controller_hosted_call_before_it_is_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: str
) -> None:
    from tests.unit.test_tool_router import _Executor, _Guardrails

    guardrails = _Guardrails()
    guardrails.decision = decision
    async with package_env(tmp_path, "sqlite") as env, serving(monkeypatch) as service:
        await _server(env)
        router = ToolRouter(
            guardrails=guardrails, session_factory=env.factory, mcp_oauth_service=SimpleNamespace()
        )
        session, agent = _turn(OWNER)
        executor = _Executor()
        result = await router.execute(
            ToolCall(call_id="call_1", name="mcp_tasks__add_task", arguments={"title": "Milk"}),
            session,
            agent,
            _router_registry(),
            executor,
        )
    assert guardrails.evaluate_calls == 1
    assert guardrails.last_evaluate_call is not None
    assert guardrails.last_evaluate_call[1] == "mcp_tasks__add_task"
    assert executor.calls == 0
    if decision == "deny":
        assert result.is_error
        assert service.calls == []
    else:
        assert not result.is_error, result.output
        assert service.calls == [("add_task", {"title": "Milk"})]


async def test_a_hard_profile_refuses_a_controller_hosted_call_before_intaris(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.step_profiles import SEED_STEP_PROFILES, StepProfileRegistry
    from cognis.core.tool_router import TOOL_NOT_IN_PROFILE, tool_scope_for
    from cognis.models.workflow import (
        StepDefinition,
        StepProfileConfig,
        StepProfileMode,
        StepToolOverrides,
    )
    from tests.unit.test_tool_router import _Executor, _Guardrails

    scope = tool_scope_for(
        StepProfileRegistry(definitions=list(SEED_STEP_PROFILES.values())).resolve_step_profile(
            StepDefinition(
                name="work",
                type="run",
                prompt="",
                step_profile_mode=StepProfileMode.HARD,
                step_profile=StepProfileConfig(
                    tool_overrides=StepToolOverrides(include=["get_current_datetime"])
                ),
            )
        )
    )
    assert scope is not None
    guardrails = _Guardrails()
    async with package_env(tmp_path, "sqlite") as env, serving(monkeypatch) as service:
        await _server(env)
        router = ToolRouter(
            guardrails=guardrails, session_factory=env.factory, mcp_oauth_service=SimpleNamespace()
        )
        session, agent = _turn(OWNER)
        result = await router.execute(
            ToolCall(call_id="call_1", name="mcp_tasks__add_task", arguments={"title": "Milk"}),
            session,
            agent,
            _router_registry(),
            _Executor(),
            tool_scope=scope,
        )
    assert result.is_error
    assert TOOL_NOT_IN_PROFILE in str(result.output)
    assert guardrails.evaluate_calls == 0
    assert service.calls == []


async def test_a_controller_hosted_result_is_framed_as_untrusted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.core.untrusted_content import unwrap_untrusted_tool_output
    from tests.unit.test_tool_router import _Executor, _Guardrails

    async with package_env(tmp_path, "sqlite") as env, serving(monkeypatch):
        await _server(env)
        router = ToolRouter(
            guardrails=_Guardrails(),
            session_factory=env.factory,
            mcp_oauth_service=SimpleNamespace(),
        )
        session, agent = _turn(OWNER)
        result = await router.execute(
            ToolCall(call_id="call_1", name="mcp_tasks__add_task", arguments={"title": "Milk"}),
            session,
            agent,
            _router_registry(),
            _Executor(),
        )
    assert not result.is_error, result.output
    assert 'trust="untrusted"' in str(result.output)
    assert "added" in unwrap_untrusted_tool_output(str(result.output))
    assert result.metadata is not None
    assert result.metadata["content_trust"] == "untrusted"
