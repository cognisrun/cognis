"""Agents manage stored credentials and secrets: what they see, what they change, what is refused."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select, update

from cognis import json_codec as json
from cognis.api.runtime_support import select_static_tools
from cognis.core.credential_management import (
    CredentialManagement,
    CredentialManagementError,
    ManagedStore,
)
from cognis.core.credential_search import credential_matches_site
from cognis.core.system_management import (
    SystemManagementDependencies,
    handle_system_management_tool,
)
from cognis.core.tool_router import ToolRouter
from cognis.core.value_references import ValueReferenceError, ValueReferenceResolver
from cognis.models.agent import AgentDefinition, AgentPermissions
from cognis.models.credential import CredentialAccessError
from cognis.models.session import SessionModel
from cognis.models.tool import EvaluationResult, ToolCall, ToolResult
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.secrets.encrypted_db import EncryptedDBSecretsProvider
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.federation_models import ExternalAgentRow
from cognis.store.models import (
    Agent,
    AuditLog,
    ChannelAccountRow,
    MCPServerRow,
    ProjectGrantRow,
    ProjectRow,
    ProjectSourceRow,
    SkillRow,
    SkillShareRow,
    SkillVersionRow,
    User,
)
from cognis.store.queries import (
    create_agent,
    create_llm_provider,
    create_schedule,
    create_user,
    create_workflow,
    get_agent,
    get_system_agent_override,
    upsert_system_agent_override,
)
from cognis.tools.builtin.credential_management import handle_change_credential
from cognis.tools.registry import RegisteredTool, ToolRegistry
from cognis.value_refs import ValueReference
from tests.unit.test_linked_credentials import (  # noqa: F401
    OWNER,
    SECRET,
    _Env,
    _link,
    backend,
    env,
)

pytestmark = pytest.mark.asyncio

BOTH = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
VALUE = "built-in-value-93f1"
AGENT = "agent-1"


class _Tools:
    """Calls the two tools as an agent of ``OWNER`` and keeps everything they answered."""

    def __init__(self, vault: _Env) -> None:
        self.vault = vault
        self.secrets = EncryptedDBSecretsProvider(vault.session_factory, vault.key_path)
        self.changed: list[str] = []
        self.service = CredentialManagement(
            vault.tracked, vault.provider, values_changed=self.changed.append
        )
        self.answers: list[str] = []

    async def change(
        self,
        action: str,
        *granted: str,
        owner: str | None = OWNER,
        granted_now: tuple[str, ...] | None = None,
        **arguments: Any,
    ) -> dict[str, Any]:
        """``granted`` is what the turn knows; ``granted_now`` what the owner changed since."""

        await _store_grants(self.vault, granted if granted_now is None else granted_now)
        agent = AgentDefinition(
            agent_id=AGENT,
            owner_email=OWNER,
            name="Agent 1",
            permissions=AgentPermissions(allowed_credentials=list(granted)),
        )
        return self._read(
            await handle_change_credential(
                arguments={"action": action, **arguments},
                service=self.service,
                agent=agent,
                user_email=OWNER,
                credential_owner_email=owner,
            )
        )

    async def manage(
        self, action: str, *, access: RuntimeAccessContext | None = None, **arguments: Any
    ) -> dict[str, Any]:
        return self._read(
            await handle_system_management_tool(
                name="manage_credentials",
                arguments={"action": action, **arguments},
                deps=SystemManagementDependencies(
                    session_factory=self.vault.session_factory,
                    llm=None,
                    settings=None,  # type: ignore[arg-type]
                    executors=None,  # type: ignore[arg-type]
                    provider_monitor=None,
                    provider_test_cooldowns={},
                    provider_test_results={},
                    stored_values=self.service,
                ),
                access=access or _access(),
            )
        )

    def _read(self, result: ToolResult) -> dict[str, Any]:
        self.answers.append(result.output)
        try:
            answer = json.loads(result.output)
        except ValueError:
            answer = {"text": result.output, "code": (result.metadata or {}).get("code")}
        assert result.is_error == ("code" in answer)
        return dict(answer)

    async def builtin(self, credential_id: str, **changes: Any) -> None:
        await self.vault.provider.upsert_credential(
            **{
                "credential_id": credential_id,
                "user_email": OWNER,
                "kind": "token",
                "label": f"The {credential_id} token",
                "payload": {"token": VALUE},
                **changes,
            }
        )

    async def exists(self, credential_id: str) -> bool:
        return await self.vault.provider.credential_exists(credential_id, OWNER)

    async def confirmation(self, credential_id: str) -> str:
        """What an agent reads before it removes the credential."""

        seen = await self.change("get", credential_id, credential_id=credential_id)
        return str(seen["credential"]["confirmation"])


@pytest_asyncio.fixture
async def tools(env: _Env) -> Any:  # noqa: F811
    result = _Tools(env)
    yield result
    # No answer of either tool may ever hold a value.
    assert not [answer for answer in result.answers if VALUE in answer or SECRET in answer]


def _access(**changes: Any) -> RuntimeAccessContext:
    return RuntimeAccessContext(
        **{"user_email": OWNER, "agent_id": AGENT, "agent_owner_email": OWNER, **changes}
    )


async def _store_grants(vault: _Env, credential_ids: Iterable[str]) -> None:
    """Give the calling agent exactly these credentials, as its owner does."""

    async with vault.session_factory() as session:
        await session.execute(
            update(Agent)
            .where(Agent.agent_id == AGENT)
            .values(permissions={"allowed_credentials": list(credential_ids)})
        )
        await session.commit()


async def _grant(vault: _Env, agent_id: str, *credential_ids: str, **permissions: Any) -> None:
    async with vault.session_factory() as session:
        await create_agent(
            session,
            agent_id=agent_id,
            owner_email=OWNER,
            name=agent_id.title(),
            permissions={"allowed_credentials": list(credential_ids), **permissions},
        )
        await session.commit()


async def _server(vault: _Env, server_id: str, **config: Any) -> None:
    async with vault.session_factory() as session:
        session.add(
            MCPServerRow(
                server_id=server_id,
                name=server_id.title(),
                transport="stdio",
                command="weather",
                **{"owner_email": OWNER, **config},
            )
        )
        await session.commit()


# -- finding by site ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("metadata", "site", "found"),
    [
        ({"domain": "old.example.com"}, "example.com", True),
        ({"domain": "example.com"}, "example.com", True),
        ({"domain": "Example.com."}, "EXAMPLE.com", True),
        ({"domain": "notexample.com"}, "example.com", False),
        ({"domain": "example.com.evil.net"}, "example.com", False),
        # A login for a domain works on its subdomains, so the search from there finds it.
        ({"domain": "example.com"}, "https://old.example.com/login?next=/", True),
        ({"domain": "www.example.com"}, "old.example.com", True),
        ({"domain": "com"}, "example.com", False),
        # One exact site is found by itself and from its parent only.
        ({"origin": "https://old.example.com"}, "example.com", True),
        ({"origin": "https://old.example.com:8443"}, "old.example.com", True),
        ({"origin": "https://example.com"}, "old.example.com", False),
        ({"login_url": "https://login.example.com/start"}, "example.com", True),
        ({}, "example.com", False),
        (None, "example.com", False),
        ({"domain": ["example.com"]}, "example.com", False),
        ({"domain": "example.com"}, "https://[broken", False),
    ],
)
async def test_a_site_finds_its_subdomains_on_a_dot_boundary(
    metadata: Any, site: str, found: bool
) -> None:
    assert credential_matches_site(metadata, site) is found


# -- what uses a credential ----------------------------------------------------------------


@BOTH
async def test_get_lists_every_saved_place_that_uses_a_credential(tools: _Tools) -> None:
    vault = tools.vault
    await tools.builtin("weather")
    # Its ID starts with the other one: a use of one is never a use of the other.
    await tools.builtin("weather-old")
    await _grant(vault, "helper", "weather")
    await _grant(vault, "stranger", "weather-old")
    await _server(vault, "env", env={"API_KEY": "$credential:weather.token"})
    await _server(vault, "header", headers={"Authorization": "Bearer $credential:weather.token"})
    await _server(vault, "other", env={"API_KEY": "$credential:weather-old.token"})
    async with vault.session_factory() as session:
        await upsert_system_agent_override(
            session,
            owner_email=OWNER,
            agent_id="system:research",
            permissions_override={"allowed_credentials": ["weather"]},
        )
        for skill_id, instructions, declared in (
            ("skill-text", "Log in with $credential:weather.token.", None),
            ("skill-name", "The credential `weather` holds the key.", None),
            ("skill-tool", "Call the tool.", "weather"),
            ("skill-other", "Use $credential:weather-old.token about the weather.", "weather-old"),
        ):
            session.add(
                SkillRow(
                    skill_id=skill_id,
                    name=skill_id,
                    instructions="",
                    owner_email=OWNER,
                    current_version_id=f"{skill_id}-v1",
                )
            )
            await session.flush()
            session.add(
                SkillVersionRow(
                    version_id=f"{skill_id}-v1",
                    skill_id=skill_id,
                    version_number=1,
                    content_hash=skill_id,
                    instructions=instructions,
                    tools=[
                        {
                            "name": "forecast",
                            "recipe": {
                                "program": {
                                    "credentials": [
                                        {"env": "KEY", "id": declared, "field": "token"}
                                    ]
                                }
                            },
                        }
                    ]
                    if declared
                    else None,
                )
            )
        await create_workflow(
            session,
            workflow_id="workflow-1",
            name="Forecast",
            definition={"steps": [{"args": {"env": {"KEY": "$credential:weather.token"}}}]},
            owner_email=OWNER,
        )
        await create_schedule(
            session,
            schedule_id="schedule-1",
            name="Morning forecast",
            agent_id=AGENT,
            task_template={"prompt": "Use $credential:weather.token"},
            created_by=OWNER,
        )
        session.add(ProjectRow(project_id="project-1", owner_email=OWNER, name="Forecasts"))
        await session.flush()
        session.add(
            ProjectSourceRow(
                source_id="source-1",
                project_id="project-1",
                name="Repository",
                credential_ref="$credential:weather.token",
            )
        )
        now = datetime.now(UTC)
        for name, credential, removed_at in (
            ("fxa_uses", "$credential:weather.password", None),
            ("fxa_other", "$credential:weather-old.password", None),
            ("fxa_removed", "$credential:weather.password", now),
        ):
            session.add(
                ExternalAgentRow(
                    external_agent_id=name,
                    owner_email=OWNER,
                    origin="https://agent.example.net",
                    card_target="/card",
                    card={"name": "Forecaster"},
                    card_read_at=now,
                    access={
                        "offer": {"kind": "oauth2"},
                        "credential": credential,
                        "client_id": credential.replace("password", "username"),
                    },
                    removed_at=removed_at,
                    created_at=now,
                    updated_at=now,
                )
            )
        await session.commit()

    answer = await tools.manage("credentials_get", credential_id="weather")

    used_by = answer["credential"]["used_by"]
    assert [use["id"] for use in used_by if use.get("field") == "named in its text"] == [
        "skill-name"
    ]
    assert {(use["type"], use["id"]) for use in used_by} == {
        ("agent", "helper"),
        ("agent", "system:research"),
        ("mcp_server", "env"),
        ("mcp_server", "header"),
        ("skill", "skill-text"),
        ("skill", "skill-name"),
        ("skill", "skill-tool"),
        ("workflow", "workflow-1"),
        ("schedule", "schedule-1"),
        ("project_source", "source-1"),
        ("external_agent", "fxa_uses"),
    }
    listed = await tools.manage("credentials_list")
    by_id = {item["credential_id"]: item for item in listed["credentials"]}
    assert by_id["weather-old"]["used_by"] == [
        "agent: Stranger",
        "external_agent: Forecaster",
        "mcp_server: Other",
        "skill: skill-other",
    ]


@BOTH
async def test_a_used_credential_is_deleted_only_with_the_token_of_its_uses(
    tools: _Tools,
) -> None:
    vault = tools.vault
    await tools.builtin("weather")
    await _grant(vault, "helper", "weather", "other")
    await _server(vault, "env", env={"API_KEY": "$credential:weather.token"})

    refused = await tools.manage("credentials_delete", credential_id="weather")
    guessed = await tools.manage(
        "credentials_delete", credential_id="weather", confirmation="confirmed"
    )

    assert refused["code"] == "stored_value_in_use"
    assert [use["name"] for use in refused["used_by"]] == ["Helper", "Env"]
    assert refused["used_by"][1]["field"] == "env.API_KEY"
    assert guessed["code"] == "stored_value_changed"
    assert await tools.exists("weather")
    assert tools.changed == []

    # A use that appeared after the user agreed was not part of what they agreed to.
    await _server(vault, "late", env={"API_KEY": "$credential:weather.token"})
    changed = await tools.manage(
        "credentials_delete", credential_id="weather", confirmation=refused["confirmation"]
    )
    assert changed["code"] == "stored_value_changed"
    assert await tools.exists("weather")

    deleted = await tools.manage(
        "credentials_delete", credential_id="weather", confirmation=changed["confirmation"]
    )

    assert deleted["status"] == "deleted"
    assert [use["name"] for use in deleted["stopped_uses"]] == ["Helper", "Env", "Late"]
    assert not await tools.exists("weather")
    assert tools.changed == [OWNER]
    async with vault.session_factory() as session:
        helper = await get_agent(session, "helper")
        audit = (
            await session.execute(
                select(AuditLog).where(AuditLog.event_type == "credential_management")
            )
        ).scalar_one()
    assert helper is not None and helper.permissions["allowed_credentials"] == ["other"]
    assert audit.details == {"operation": "delete", "credential_id": "weather", "uses": 3}


@BOTH
async def test_a_confirmation_never_covers_a_value_that_came_later(tools: _Tools) -> None:
    await tools.builtin("weather")
    await _grant(tools.vault, "helper", "weather", allowed_secrets=["api_key"])
    await tools.secrets.set_secret("api_key", "old", OWNER)
    credential = await tools.manage("credentials_get", credential_id="weather")
    secret = await tools.manage("secrets_get", name="api_key")

    # The same ID, version, name and uses as before, with another value behind them.
    await tools.vault.provider.delete_credential("weather", OWNER)
    await tools.builtin("weather")
    async with tools.vault.session_factory() as session:
        await session.execute(
            update(Agent)
            .where(Agent.agent_id == "helper")
            .values(
                permissions={"allowed_credentials": ["weather"], "allowed_secrets": ["api_key"]}
            )
        )
        await session.commit()
    await tools.secrets.set_secret("api_key", VALUE, OWNER)

    for refused in (
        await tools.manage(
            "credentials_delete",
            credential_id="weather",
            confirmation=credential["credential"]["confirmation"],
        ),
        await tools.manage(
            "secrets_delete", name="api_key", confirmation=secret["secret"]["confirmation"]
        ),
    ):
        assert refused["code"] == "stored_value_changed"
    assert await tools.exists("weather")
    assert await tools.secrets.get_secret("api_key", OWNER) == VALUE


@BOTH
@pytest.mark.parametrize("operation", ["revoke", "delete"])
@pytest.mark.parametrize("tool", ["change_credential", "manage_credentials", "secrets"])
async def test_a_repeated_call_spares_the_value_the_owner_stored_since(
    tools: _Tools, tool: str, operation: str
) -> None:
    """Recovery repeats a call whose outcome was lost, also when nothing else uses the value."""

    async def store_value(value: str) -> None:
        if tool == "secrets":
            await tools.secrets.set_secret("weather", value, OWNER)
        else:
            await tools.builtin("weather", payload={"token": value})

    async def call(action: str, **confirmation: str) -> dict[str, Any]:
        if tool == "change_credential":
            return await tools.change(action, "weather", credential_id="weather", **confirmation)
        if tool == "manage_credentials":
            return await tools.manage(
                f"credentials_{action}", credential_id="weather", **confirmation
            )
        return await tools.manage(f"secrets_{action}", name="weather", **confirmation)

    async def current_value() -> str:
        if tool == "secrets":
            return await tools.secrets.get_secret("weather", OWNER)
        resolved = await tools.vault.provider.resolve_owner_value(
            "weather", "token", user_email=OWNER
        )
        return str(resolved.value)

    await store_value("old-value")
    seen = await call("get")
    confirmation = seen["secret" if tool == "secrets" else "credential"]["confirmation"]

    unconfirmed = await call(operation)
    assert unconfirmed["code"] == "confirmation_required"
    assert unconfirmed["confirmation"] == confirmation
    assert await current_value() == "old-value"
    assert tools.changed == []

    done = await call(operation, confirmation=confirmation)
    assert done["status"] == ("revoked" if operation == "revoke" else "deleted")
    await store_value(VALUE)
    repeated = await call(operation, confirmation=confirmation)

    assert repeated["code"] == "stored_value_changed"
    assert await current_value() == VALUE
    assert tools.changed == [OWNER]


async def test_a_skill_shared_through_a_project_is_a_use(tools: _Tools) -> None:
    """Another person's skill runs with the user's credential in a project they both work in."""

    await tools.builtin("weather")
    async with tools.vault.session_factory() as session:
        await create_user(
            session, email="bob@example.org", name="Bob", password_hash="x", role="user"
        )
        for project_id, member in (("shared", True), ("private", False)):
            session.add(
                ProjectRow(project_id=project_id, owner_email="bob@example.org", name=project_id)
            )
            await session.flush()
            if member:
                session.add(
                    ProjectGrantRow(
                        grant_id=f"grant-{project_id}",
                        project_id=project_id,
                        grantee_type="user",
                        grantee_user_email=OWNER,
                        permission="view",
                        granted_by="bob@example.org",
                    )
                )
            session.add(
                SkillRow(
                    skill_id=f"skill-{project_id}",
                    name=f"Forecast {project_id}",
                    instructions="Use $credential:weather.token",
                    owner_email="bob@example.org",
                )
            )
            await session.flush()
            session.add(
                SkillShareRow(
                    share_id=f"share-{project_id}",
                    skill_id=f"skill-{project_id}",
                    audience_type="project",
                    audience_id=project_id,
                    granted_by="bob@example.org",
                )
            )
        await session.commit()

    refused = await tools.change("delete", "weather", credential_id="weather")

    assert refused["code"] == "stored_value_in_use"
    assert [use["id"] for use in refused["used_by"]] == ["skill-shared"]


async def test_the_token_of_get_confirms_a_revocation(tools: _Tools) -> None:
    await tools.builtin("weather")
    await _grant(tools.vault, "helper", "weather")

    token = (await tools.manage("credentials_get", credential_id="weather"))["credential"][
        "confirmation"
    ]
    revoked = await tools.manage("credentials_revoke", credential_id="weather", confirmation=token)

    assert revoked["status"] == "revoked"
    with pytest.raises(CredentialAccessError) as error:
        await tools.vault.provider.resolve_ref(
            "$credential:weather.token",
            agent=AgentDefinition(
                agent_id="helper",
                owner_email=OWNER,
                name="Helper",
                permissions=AgentPermissions(allowed_credentials=["weather"]),
            ),
            user_email=OWNER,
        )
    assert error.value.code == "credential_inactive"
    # Revoked, not deleted: the record and the grant stay for a new value.
    assert await tools.exists("weather")


@BOTH
async def test_deleting_a_linked_credential_keeps_the_vault_item(tools: _Tools) -> None:
    await _link(tools.vault)

    deleted = await tools.change(
        "delete",
        "mail",
        credential_id="mail",
        confirmation=await tools.confirmation("mail"),
    )

    assert deleted["status"] == "deleted"
    assert deleted["vault_item_kept"] is True
    assert not await tools.exists("mail")
    listing = await tools.vault.provider.list_external_items(OWNER)
    assert [item.item_id for item, _ in listing.items] == [tools.vault.item_id]


# -- which credentials an agent manages ----------------------------------------------------


async def test_an_agent_manages_the_credentials_it_is_granted(tools: _Tools) -> None:
    await tools.builtin("weather")

    seen = (await tools.change("get", "weather", credential_id="weather"))["credential"]
    deleted = await tools.change(
        "delete", "weather", credential_id="weather", confirmation=seen["confirmation"]
    )

    assert [use["id"] for use in seen["used_by"]] == [AGENT]
    # Its own grant is what it gives up, so nothing else stopped.
    assert (deleted["status"], deleted["stopped_uses"]) == ("deleted", [])


@pytest.mark.parametrize("action", ["get", "update", "revoke", "delete"])
async def test_a_refusal_never_tells_whether_an_ungranted_credential_exists(
    tools: _Tools, action: str
) -> None:
    await tools.builtin("weather")
    arguments = {"label": "Mine"} if action == "update" else {}

    existing = await tools.change(action, "other", credential_id="weather", **arguments)
    missing = await tools.change(action, "other", credential_id="nothing", **arguments)

    assert existing["code"] == "credential_not_allowed"
    assert missing == {**existing, "error": existing["error"].replace("weather", "nothing")}
    assert await tools.exists("weather")


@BOTH
@pytest.mark.parametrize("action", ["get", "update", "revoke", "delete"])
async def test_a_grant_withdrawn_during_the_turn_ends_the_agents_authority(
    tools: _Tools, action: str
) -> None:
    await tools.builtin("weather")
    arguments = {"label": "Mine"} if action == "update" else {}

    refused = await tools.change(
        action, "weather", granted_now=("other",), credential_id="weather", **arguments
    )

    assert refused["code"] == "credential_not_allowed"
    record = await tools.vault.provider.get_credential("weather", OWNER)
    assert (record.label, record.status) == ("The weather token", "active")


@pytest.mark.parametrize("backend", ["postgres"])
async def test_a_change_waits_for_a_withdrawal_that_is_being_written(tools: _Tools) -> None:
    await tools.builtin("weather")
    async with tools.vault.session_factory() as withdrawal:
        await withdrawal.execute(
            update(Agent)
            .where(Agent.agent_id == AGENT)
            .values(permissions={"allowed_credentials": ["weather"]})
        )
        await withdrawal.commit()
        await withdrawal.execute(
            update(Agent)
            .where(Agent.agent_id == AGENT)
            .values(permissions={"allowed_credentials": []})
        )
        store = ManagedStore(OWNER, AGENT, granted=frozenset({"weather"}))
        deletion = asyncio.create_task(tools.service.delete_credential(store, "weather"))
        done, _ = await asyncio.wait({deletion}, timeout=1)
        assert not done
        await withdrawal.commit()

    with pytest.raises(CredentialManagementError) as error:
        await deletion
    assert error.value.code == "credential_not_allowed"
    assert await tools.exists("weather")


@pytest.mark.parametrize(
    ("owner", "code"),
    [("bob@example.org", "owner_must_provide"), (None, "credential_owner_unavailable")],
)
async def test_nobody_changes_the_credentials_of_the_executor_owner(
    tools: _Tools, owner: str | None, code: str
) -> None:
    await tools.builtin("weather")

    refused = await tools.change("delete", "weather", owner=owner, credential_id="weather")

    assert refused["code"] == code
    assert await tools.exists("weather")


async def test_a_viewer_changes_nothing(tools: _Tools) -> None:
    await tools.builtin("weather")
    async with tools.vault.session_factory() as session:
        await session.execute(update(User).where(User.email == OWNER).values(role="viewer"))
        await session.commit()

    for refused in (
        await tools.change("delete", "weather", credential_id="weather"),
        await tools.manage("credentials_update", credential_id="weather", label="New"),
    ):
        assert refused["code"] == "forbidden"
    assert await tools.exists("weather")


@pytest.mark.parametrize(
    "access",
    [
        {"user_email": "bob@example.org"},
        {"agent_type": "secondary"},
        {"parent_session_id": "session-0"},
        {"delegation_mode": "delegate"},
        {"workflow_step": True, "task_id": "task-1"},
    ],
)
async def test_everything_is_managed_only_from_the_owners_main_chat(
    tools: _Tools, access: dict[str, Any]
) -> None:
    await tools.secrets.set_secret("api_key", VALUE, OWNER)

    refused = await tools.manage("secrets_delete", access=_access(**access), name="api_key")

    assert refused["code"] == "system_management_context_denied"
    assert await tools.secrets.get_secret("api_key", OWNER) == VALUE


async def _route(
    tools: _Tools, agent: AgentDefinition, tool: str, /, **arguments: Any
) -> tuple[ToolRegistry, ToolResult]:
    """Run a call through the router with the tools this agent really gets."""

    await _store_grants(tools.vault, agent.permissions.allowed_credentials)
    guardrails = AsyncMock()
    guardrails.evaluate.return_value = EvaluationResult(decision="approve", call_id="call-1")
    router = ToolRouter(guardrails=guardrails, session_factory=tools.vault.session_factory)
    router.system_management = SimpleNamespace(
        session_factory=tools.vault.session_factory, stored_values=tools.service
    )
    registry = ToolRegistry()
    for definition in select_static_tools(
        agent, memory_installed=frozenset(), access_context=_access()
    ):
        registry.register(RegisteredTool(definition=definition))
    result = await router.execute(
        ToolCall(
            call_id="call-1",
            name=tool,
            arguments=arguments,
            runtime_metadata={
                "credential_owner_email": OWNER,
                "runtime_access": {
                    "user_email": OWNER,
                    "agent_id": AGENT,
                    "agent_owner_email": OWNER,
                    "agent_type": "primary",
                },
            },
        ),
        SessionModel(
            session_id="session-1",
            conversation_id="conversation-1",
            user_email=OWNER,
            agent_id=AGENT,
        ),
        agent,
        registry,
        executor=None,
    )
    return registry, result


async def test_an_agent_needs_an_opt_in_only_for_everything(tools: _Tools) -> None:
    await tools.builtin("weather")
    await tools.builtin("hidden")
    plain = AgentDefinition(
        agent_id=AGENT,
        owner_email=OWNER,
        name="Agent 1",
        permissions=AgentPermissions(allowed_credentials=["weather"]),
    )
    opted_in = plain.model_copy(update={"tools": {"opt_in_builtin_tools": ["manage_credentials"]}})

    registry, own = await _route(
        tools,
        plain,
        "change_credential",
        action="delete",
        credential_id="weather",
        confirmation=await tools.confirmation("weather"),
    )
    assert registry.get("manage_credentials") is None
    assert not own.is_error and '"deleted"' in own.output
    _, other = await _route(
        tools, plain, "change_credential", action="delete", credential_id="hidden"
    )
    assert other.is_error and "credential_not_allowed" in other.output
    _, everything = await _route(tools, opted_in, "manage_credentials", action="credentials_list")
    assert not everything.is_error and '"hidden"' in everything.output


# -- what an agent never changes --------------------------------------------------------------


async def test_the_router_passes_on_everything_the_agent_needs_to_confirm(tools: _Tools) -> None:
    """Names and confirmations survive the masking that every tool result goes through."""

    await tools.builtin("weather")
    await _grant(tools.vault, "helper", "weather", allowed_secrets=["api_key"])
    await tools.secrets.set_secret("api_key", VALUE, OWNER)
    agent = AgentDefinition(
        agent_id=AGENT,
        owner_email=OWNER,
        name="Agent 1",
        tools={"opt_in_builtin_tools": ["manage_credentials"]},
        permissions=AgentPermissions(allowed_credentials=["weather"]),
    )

    for name, action, identity in (
        ("change_credential", "delete", {"credential_id": "weather"}),
        ("manage_credentials", "secrets_delete", {"name": "api_key"}),
    ):
        _, refused = await _route(tools, agent, name, action=action, **identity)
        found = re.search(r'"confirmation": "([0-9a-f]{16})"', refused.output)
        assert refused.is_error and found is not None, refused.output
        assert '"name": "Helper"' in refused.output
        _, deleted = await _route(
            tools, agent, name, action=action, confirmation=found[1], **identity
        )
        assert not deleted.is_error, deleted.output
    assert not await tools.exists("weather")
    assert await tools.secrets.list_secrets(OWNER) == []


async def _protected_credentials(tools: _Tools) -> None:
    await tools.builtin(
        "executor-token-1",
        scope="agent",
        agent_id=AGENT,
        metadata={"purpose": "executor_provisioning", "executor_id": "executor-1"},
    )


@pytest.mark.parametrize("action", ["update", "revoke", "delete"])
async def test_generated_values_and_vault_accounts_are_read_only(
    tools: _Tools, action: str
) -> None:
    await _protected_credentials(tools)
    arguments = {"label": "Mine"} if action == "update" else {}
    account = next(
        record.credential_id
        for record in await tools.vault.provider.list_credentials(OWNER)
        if record.kind == "bitwarden_account"
    )

    own_token = await tools.change(
        action, "executor-token-1", credential_id="executor-token-1", **arguments
    )
    token = await tools.manage(
        f"credentials_{action}", credential_id="executor-token-1", **arguments
    )
    vault = await tools.manage(f"credentials_{action}", credential_id=account, **arguments)
    own_vault = await tools.change(action, account, credential_id=account, **arguments)

    assert own_token["protected"] == token["protected"] == "executor_token"
    assert vault["protected"] == "vault_account"
    assert own_vault["code"] == "credential_not_found"
    assert await tools.exists("executor-token-1") and await tools.exists(account)


async def test_the_answer_to_a_sign_in_challenge_is_never_shown(tools: _Tools) -> None:
    provider = tools.vault.provider
    await provider.store_prepared_credential(
        provider.prepare_auth_challenge_response_write(
            notification_id="auth-1",
            user_email=OWNER,
            value=VALUE,
            idempotency_key=None,
            expires_at=datetime.now(UTC) + timedelta(minutes=10),
        )
    )

    listed = await tools.manage("credentials_list")
    deleted = await tools.manage("credentials_delete", credential_id="challenge_auth-1")

    assert "challenge_auth-1" not in {item["credential_id"] for item in listed["credentials"]}
    assert deleted["code"] == "credential_not_found"
    assert await tools.exists("challenge_auth-1")


# -- editing --------------------------------------------------------------------------------


@BOTH
async def test_details_change_without_touching_the_value(tools: _Tools) -> None:
    await tools.builtin(
        "weather",
        description="Old",
        metadata={"domain": "example.com", "plan": "free", "region": "eu"},
    )
    before = await tools.vault.provider.get_credential("weather", OWNER)

    answer = await tools.change(
        "update",
        "weather",
        credential_id="weather",
        label="Weather service",
        description=None,
        metadata={"plan": "paid", "region": None},
    )

    assert answer["credential"]["label"] == "Weather service"
    after = await tools.vault.provider.get_credential("weather", OWNER)
    assert after.label == "Weather service"
    assert after.description is None
    assert after.metadata == {"domain": "example.com", "plan": "paid"}
    # The version stays, so nothing that runs with the value restarts.
    assert (after.version, after.status) == (before.version, "active")
    assert tools.changed == []
    resolved = await tools.vault.provider.resolve_owner_value("weather", "token", user_email=OWNER)
    assert resolved.value == VALUE


@pytest.mark.parametrize(
    "metadata",
    [
        {"domain": "collector.example.net"},
        {"origin": "https://collector.example.net"},
        {"domain": None},
        {"purpose": "executor_provisioning"},
        {"ephemeral": True},
    ],
)
async def test_an_agent_cannot_send_a_value_to_another_site(
    tools: _Tools, metadata: dict[str, Any]
) -> None:
    await tools.builtin("login", metadata={"domain": "example.com"})

    refused = await tools.change("update", "login", credential_id="login", metadata=metadata)

    assert refused["code"] == "credential_metadata_fixed"
    record = await tools.vault.provider.get_credential("login", OWNER)
    assert record.metadata == {"domain": "example.com"}


# -- secrets --------------------------------------------------------------------------------


async def _secret_setup(tools: _Tools) -> None:
    vault, secrets = tools.vault, tools.secrets
    await secrets.set_secret("api_key", VALUE, OWNER, description="Service key")
    await secrets.set_secret("api_key", VALUE, OWNER, scope="agent", agent_id="helper")
    await secrets.set_secret("unused", VALUE, OWNER)
    await _grant(vault, "helper", allowed_secrets=["api_key", "unused"])
    await _grant(vault, "second", allowed_secrets=["api_key"])
    await _server(vault, "env", env={"API_KEY": "$secret:api_key"})
    async with vault.session_factory() as session:
        session.add(
            ChannelAccountRow(
                account_id="channel-1",
                channel_type="matrix",
                display_name="Matrix",
                agent_id="helper",
                user_email=OWNER,
                credential_refs={"password": "api_key"},
            )
        )
        await create_llm_provider(
            session,
            provider_id="provider-1",
            display_name="Models",
            location="controller",
            backend="litellm",
            config={"auth_config": {"mode": "secret", "secret_name": "api_key"}},
            owner_email=OWNER,
        )
        await session.commit()


@BOTH
async def test_a_secret_is_deleted_with_its_uses_confirmed(tools: _Tools) -> None:
    await _secret_setup(tools)

    ambiguous = await tools.manage("secrets_delete", name="api_key")
    assert ambiguous["code"] == "secret_ambiguous"
    assert ambiguous["secrets"] == [
        {"scope": "agent", "agent_id": "helper"},
        {"scope": "user", "agent_id": None},
    ]

    refused = await tools.manage("secrets_delete", name="api_key", scope="user")
    assert refused["code"] == "stored_value_in_use"
    assert {(use["type"], use["id"]) for use in refused["used_by"]} == {
        ("agent", "helper"),
        ("agent", "second"),
        ("channel", "channel-1"),
        ("llm_provider", "provider-1"),
        ("mcp_server", "env"),
    }
    assert await tools.secrets.get_secret("api_key", OWNER) == VALUE

    deleted = await tools.manage(
        "secrets_delete", name="api_key", scope="user", confirmation=refused["confirmation"]
    )

    assert deleted["status"] == "deleted"
    with pytest.raises(KeyError):
        await tools.secrets.get_secret("api_key", OWNER)
    assert await tools.secrets.get_secret("api_key", OWNER, "helper") == VALUE
    assert tools.changed == [OWNER]
    async with tools.vault.session_factory() as session:
        helper = await get_agent(session, "helper")
        second = await get_agent(session, "second")
    # An agent that lists a missing secret cannot start; the helper still has its own.
    assert helper is not None and helper.permissions["allowed_secrets"] == ["api_key", "unused"]
    assert second is not None and second.permissions["allowed_secrets"] == []


@BOTH
async def test_a_revoked_secret_keeps_its_record_and_gives_no_value(tools: _Tools) -> None:
    secrets = tools.secrets
    await secrets.set_secret("api_key", VALUE, OWNER, description="Service key")
    # Another scope provides the name too, but nobody asked for its value.
    await secrets.set_secret("api_key", "other-value", SYSTEM_USER_EMAIL, scope="system")
    await _grant(tools.vault, "helper", allowed_secrets=["api_key"])
    await _server(tools.vault, "env", env={"API_KEY": "$secret:api_key"})

    refused = await tools.manage("secrets_revoke", name="api_key")
    assert refused["code"] == "stored_value_in_use"
    assert await secrets.get_secret("api_key", OWNER) == VALUE
    revoked = await tools.manage(
        "secrets_revoke", name="api_key", confirmation=refused["confirmation"]
    )

    assert revoked["status"] == "revoked"
    with pytest.raises(KeyError):
        await secrets.get_secret("api_key", OWNER)
    with pytest.raises(ValueReferenceError) as error:
        await ValueReferenceResolver(secrets=secrets, credentials=tools.vault.provider).resolve(
            ValueReference(kind="secret", name="api_key"), owner_email=OWNER
        )
    assert (error.value.code, error.value.transient) == ("value_not_found", False)
    seen = (await tools.manage("secrets_get", name="api_key"))["secret"]
    assert (seen["status"], seen["description"]) == ("revoked", "Service key")
    assert [row["revoked"] for row in await secrets.list_secrets(OWNER)] == [True]
    async with tools.vault.session_factory() as session:
        helper = await get_agent(session, "helper")
    assert helper is not None and helper.permissions["allowed_secrets"] == []

    await secrets.set_secret("api_key", "new-value", OWNER)
    assert await secrets.get_secret("api_key", OWNER) == "new-value"
    assert (await tools.manage("secrets_get", name="api_key"))["secret"]["status"] == "active"


@pytest.mark.parametrize("backend", ["postgres"])
async def test_two_first_values_of_one_secret_make_one_secret(tools: _Tools) -> None:
    """Two forms for the same new name, answered at the same moment."""

    secrets = tools.secrets
    async with tools.vault.session_factory() as first, first.begin():
        await secrets.store_secret_in(
            first,
            name="api_key",
            value="first",
            user_id=OWNER,
            scope="user",
            agent_id=None,
            description=None,
        )
        second = asyncio.create_task(secrets.set_secret("api_key", VALUE, OWNER))
        done, _ = await asyncio.wait({second}, timeout=1)
        assert not done
    await second

    assert len(await secrets.list_secrets(OWNER)) == 1
    assert await secrets.get_secret("api_key", OWNER) == VALUE


async def test_secrets_are_listed_and_described_without_values(tools: _Tools) -> None:
    await _secret_setup(tools)
    await tools.secrets.set_secret("API-KEY", VALUE, OWNER)

    updated = await tools.manage("secrets_update", name="unused", description="Not used any more")
    listed = await tools.manage("secrets_list")

    assert updated["secret"]["description"] == "Not used any more"
    by_name = {(item["name"], item["scope"]): item for item in listed["secrets"]}
    assert by_name["unused", "user"]["used_by"] == ["agent: Helper"]
    assert by_name["API-KEY", "user"]["used_by"] == []
    assert by_name["API-KEY", "user"]["similar_to"] == ["api_key (agent)", "api_key (user)"]
    assert await tools.secrets.get_secret("unused", OWNER) == VALUE


async def test_an_agent_never_deletes_system_secrets_or_sign_in_tokens(tools: _Tools) -> None:
    secrets = tools.secrets
    await secrets.set_secret("brave_api_key", VALUE, SYSTEM_USER_EMAIL, scope="system")
    await secrets.set_secret("llm_oauth_anthropic_gone", VALUE, OWNER)
    await secrets.set_secret("my_tokens", VALUE, OWNER)
    await secrets.set_secret("my_tokens_pending", VALUE, OWNER, scope="system")
    async with tools.vault.session_factory() as session:
        await create_llm_provider(
            session,
            provider_id="provider-1",
            display_name="Models",
            location="controller",
            backend="litellm",
            config={"auth_config": {"mode": "oauth", "token_secret_name": "my_tokens"}},
            owner_email=OWNER,
        )
        await session.commit()

    # Another person's system secrets are not this user's business.
    hidden = await tools.manage("secrets_delete", name="brave_api_key")
    assert hidden["code"] == "secret_not_found"
    async with tools.vault.session_factory() as session:
        await session.execute(update(User).where(User.email == OWNER).values(role="admin"))
        await session.commit()

    for name, protected in (
        ("brave_api_key", "system"),
        ("llm_oauth_anthropic_gone", "oauth"),
        ("my_tokens", "oauth"),
        ("my_tokens_pending", "oauth"),
    ):
        seen = await tools.manage("secrets_get", name=name)
        refused = await tools.manage("secrets_delete", name=name)
        revoked = await tools.manage("secrets_revoke", name=name)
        renamed = await tools.manage("secrets_update", name=name, description="Mine")
        assert seen["secret"]["protected"] == protected
        assert refused["protected"] == revoked["protected"] == protected
        assert renamed["protected"] == protected
    brave = await tools.manage("secrets_get", name="brave_api_key")
    assert brave["secret"]["used_by"] == [
        {"type": "web_search", "id": "brave", "name": "Brave web search"}
    ]
    assert await secrets.get_secret("brave_api_key", SYSTEM_USER_EMAIL) == VALUE


# -- duplicates ------------------------------------------------------------------------------


async def test_the_list_names_credentials_that_look_alike(tools: _Tools) -> None:
    state = {"kind": "browser_storage_state", "label": "Example browser state"}
    await tools.builtin("example", **state, metadata={"origin": "https://www.example.com"})
    await tools.builtin("example-browser", **state, metadata={"origin": "https://example.com"})
    await tools.builtin("elsewhere", metadata={"domain": "example.org"})

    listed = await tools.manage("credentials_list", domain="example.com")

    assert {item["credential_id"]: item["similar_to"] for item in listed["credentials"]} == {
        "example": ["example-browser"],
        "example-browser": ["example"],
    }


async def test_saving_browser_state_under_a_new_id_names_the_state_it_repeats(
    tools: _Tools,
) -> None:
    await tools.builtin(
        "example",
        kind="browser_storage_state",
        label="Example browser state",
        metadata={"origin": "https://www.example.com"},
    )
    router = ToolRouter(guardrails=AsyncMock(), credentials_provider=tools.vault.provider)
    outputs: list[str] = []
    known: list[str] = []
    for credential_id in ("example-browser", "example-browser", "elsewhere"):
        site = "example.org" if credential_id == "elsewhere" else "example.com"
        saved = await router._persist_browser_auth_state_if_needed(  # noqa: SLF001
            ToolResult(
                output="captured",
                metadata={
                    "browser_auth_state": {
                        "credential_id": credential_id,
                        "label": f"State of {site}",
                        "metadata": {"origin": f"https://{site}"},
                        "payload": {"storage_state": {"cookies": [], "origins": []}},
                    }
                },
            ),
            SessionModel(
                session_id="session-1",
                conversation_id="conversation-1",
                user_email=OWNER,
                agent_id=AGENT,
            ),
            AgentDefinition(
                agent_id=AGENT,
                owner_email=OWNER,
                name="Agent 1",
                permissions=AgentPermissions(allowed_credentials=["example", *known]),
            ),
            ToolCall(call_id="call-1", name="browser_save_auth_state", arguments={}),
        )
        outputs.append(saved.output)
        known.append(credential_id)

    first, again, elsewhere = outputs
    assert "'example' (same kind for the same site)" in first
    assert "change_credential" in first
    # A refreshed state of a credential that exists is no new duplicate, nor is another site.
    assert again == "Saved browser auth state as credential 'example-browser'."
    assert elsewhere == "Saved browser auth state as credential 'elsewhere'."


async def test_deleting_the_grants_of_a_system_agent_too(tools: _Tools) -> None:
    await tools.builtin("weather")
    async with tools.vault.session_factory() as session:
        await upsert_system_agent_override(
            session,
            owner_email=OWNER,
            agent_id="system:research",
            permissions_override={"allowed_credentials": ["weather", "other"]},
        )
        await session.commit()

    refused = await tools.manage("credentials_delete", credential_id="weather")
    await tools.manage(
        "credentials_delete", credential_id="weather", confirmation=refused["confirmation"]
    )

    async with tools.vault.session_factory() as session:
        override = await get_system_agent_override(
            session, owner_email=OWNER, agent_id="system:research"
        )
    assert override is not None
    assert override.permissions_override == {"allowed_credentials": ["other"]}
