"""REST for picking stored values: vault items by name, linking, and what an MCP server reports."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from cognis.api.app import create_app
from cognis.providers.credentials.external import VaultwardenCredentialSource
from cognis.providers.credentials.vaultwarden_connection import VaultwardenConnections
from cognis.store.models import Agent, CredentialRow, ExecutorRow
from cognis.store.queries import create_agent, create_executor, create_user
from tests.unit.store_connections import add_store_connection
from tests.unit.vaultwarden_fake import COLLECTION_ID, COLLECTION_NAME, FakeServer

ALICE = "alice@example.com"
BOB = "bob@example.com"
ROOT = "root@example.com"
PASSWORD = "vault-password-value"


class Api:
    def __init__(self, client: TestClient, vault: FakeServer) -> None:
        self.client = client
        self.vault = vault
        self.state = client.app.state  # type: ignore[attr-defined]

    def __call__(
        self, method: str, path: str, *, user: str = ALICE, status: int = 200, **kwargs: Any
    ) -> Any:
        token = self.state.auth_provider.sign_access_token(
            user, user, "admin" if user == ROOT else "user"
        )
        response = self.client.request(
            method, f"/api/v1{path}", headers={"Authorization": f"Bearer {token}"}, **kwargs
        )
        assert response.status_code == status, response.text
        assert PASSWORD not in response.text
        return response.json()

    def run(self, function: Any) -> Any:
        return self.client.portal.call(function)  # type: ignore[union-attr]

    def scalars(self, statement: Any) -> list[Any]:
        async def read() -> list[Any]:
            async with self.state.session_factory() as session:
                return list((await session.execute(statement)).scalars())

        return self.run(read)


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Api]:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    vault = FakeServer()
    with TestClient(create_app()) as client:
        state = client.app.state  # type: ignore[attr-defined]
        opened: list[VaultwardenConnections] = []

        async def seed() -> None:
            credentials = state.providers.credentials
            connections = VaultwardenConnections(
                session_factory=state.session_factory,
                read_account=credentials.read_owner_credential,
                replica_id="unit-replica",
                sleep=lambda _: asyncio.sleep(3600),
                http_client_factory=lambda: httpx.AsyncClient(
                    transport=httpx.MockTransport(vault.handler)
                ),
            )
            opened.append(connections)
            credentials.external_sources["vaultwarden"] = VaultwardenCredentialSource(connections)
            async with state.session_factory() as session:
                for email in (ALICE, BOB, ROOT):
                    await create_user(
                        session,
                        email=email,
                        name=email,
                        password_hash="h",
                        role="admin" if email == ROOT else "user",
                    )
                await create_agent(session, agent_id="agent-1", owner_email=ALICE, name="Agent")
                await create_executor(
                    session,
                    executor_id="exec-1",
                    name="Workstation",
                    executor_type="websocket",
                    config={"mcp_server_ids": ["mcp-1"]},
                    owner_email=ALICE,
                )
                await session.commit()
            await add_store_connection(credentials, state.session_factory, ALICE, "home")

        client.portal.call(seed)  # type: ignore[union-attr]
        try:
            yield Api(client, vault)
        finally:
            for connections in opened:
                client.portal.call(connections.aclose)  # type: ignore[union-attr]


def _item(api: Api, name: str = "Účet: Weather API") -> str:
    return api.vault.add(
        api.vault.legacy_cipher(
            name=name,
            login={"username": "alice", "password": PASSWORD},
            fields=[("API key", PASSWORD, 1)],
        )
    )


def _server(**values: Any) -> dict[str, Any]:
    return {
        "server_id": "mcp-1",
        "name": "Weather",
        "transport": "stdio",
        "command": "weather",
        **values,
    }


def test_vault_items_are_listed_by_name_for_their_owner_only(api: Api) -> None:
    item_id = _item(api)
    _item(api, "Mail")

    everything = api("GET", "/credential-stores/home/items")
    found = api("GET", "/credential-stores/home/items", params={"query": "weather"})
    elsewhere = api("GET", "/credential-stores/home/items", params={"collection_id": "none"})

    assert len(everything["items"]) == 2
    assert everything["collections"] == [
        {"collection_id": COLLECTION_ID, "name": COLLECTION_NAME, "writable": True}
    ]
    assert found["items"] == [
        {
            "item_id": item_id,
            "name": "Účet: Weather API",
            "item_type": "login",
            "field_names": found["items"][0]["field_names"],
            "collection_ids": [COLLECTION_ID],
            "linked_credential_id": None,
        }
    ]
    assert {"username", "password", "fields.API key"} <= set(found["items"][0]["field_names"])
    assert elsewhere["items"] == []
    assert (found["state"], found["truncated"]) == ("ok", False)
    for user, connection in ((BOB, "home"), (ROOT, "home"), (ALICE, "unknown")):
        api("GET", f"/credential-stores/{connection}/items", user=user, status=404)


def test_an_unreachable_vault_is_a_state_and_not_an_empty_list(api: Api) -> None:
    api.vault.online = False

    listing = api("GET", "/credential-stores/home/items")

    assert (listing["state"], listing["items"]) == ("source_unavailable", [])


def test_picking_an_item_twice_gives_one_credential_and_no_agent_a_grant(api: Api) -> None:
    body = {"connection_id": "home", "item_id": _item(api)}

    first = api("POST", "/credentials/link", json=body)
    second = api("POST", "/credentials/link", json=body)

    assert first == second
    assert (first["source"], first["connection_id"]) == ("vaultwarden", "home")
    assert first["credential_id"].startswith("ucet-weather-api-")
    assert "password" in first["field_names"]
    rows = api.scalars(select(CredentialRow).where(CredentialRow.source == "vaultwarden"))
    assert [row.credential_id for row in rows] == [first["credential_id"]]
    assert api.scalars(select(Agent.permissions).where(Agent.agent_id == "agent-1")) in (
        [None],
        [{}],
    )
    [item] = api("GET", "/credential-stores/home/items")["items"]
    assert item["linked_credential_id"] == first["credential_id"]

    # A revoked link stays revoked; picking the item again is a new decision of the owner.
    api("POST", f"/credentials/{first['credential_id']}/revoke")
    again = api("POST", "/credentials/link", json=body)
    assert again["credential_id"] != first["credential_id"]
    assert again["status"] == "active"


def test_only_items_of_the_own_vault_can_be_linked(api: Api) -> None:
    item_id = _item(api)

    api(
        "POST",
        "/credentials/link",
        user=BOB,
        status=404,
        json={"connection_id": "home", "item_id": item_id},
    )
    api(
        "POST",
        "/credentials/link",
        status=404,
        json={"connection_id": "home", "item_id": "unknown"},
    )
    api.vault.online = False


def test_a_server_shows_its_references_and_masks_its_literals(api: Api) -> None:
    env = {
        "API_KEY": "$credential:weather.token",
        "OLD_KEY": "$secret:legacy",
        "OTHER_TOKEN": "literal",
        "UNITS": "metric",
    }
    api("POST", "/mcp-servers", json=_server(env=env))

    [shown] = api("GET", "/mcp-servers")
    api("PUT", "/mcp-servers/mcp-1", json={"env": shown["env"], "description": "changed"})

    assert shown["env"] == {**env, "OTHER_TOKEN": "***"}
    from cognis.store.models import MCPServerRow

    assert api.scalars(select(MCPServerRow.env)) == [env]


def test_masked_sign_in_settings_survive_an_edit(api: Api) -> None:
    auth = {
        "type": "oauth2",
        "client_id": "cognis",
        "client_secret_ref": "$credential:oauth.token",
        "authorization_params": {"access_key": "literal", "audience": "weather"},
    }
    api(
        "POST",
        "/mcp-servers",
        json=_server(
            transport="streamable_http",
            command=None,
            url="https://mcp.example.org/mcp",
            auth_config=auth,
        ),
    )

    shown = api("GET", "/mcp-servers/mcp-1")["auth_config"]
    api("PUT", "/mcp-servers/mcp-1", json={"auth_config": shown})

    assert shown["client_secret_ref"] == "$credential:oauth.token"
    assert shown["authorization_params"] == {"access_key": "***", "audience": "weather"}
    from cognis.store.models import MCPServerRow

    [stored] = api.scalars(select(MCPServerRow.auth_config))
    assert stored["authorization_params"] == auth["authorization_params"]


@pytest.mark.parametrize(
    "values",
    [
        {"env": {"API_KEY": "$credential:weather.otp"}},
        {"env": {"API_KEY": "$credential:weather"}},
        {"args": ["$credential:weather.token"]},
    ],
)
def test_an_unusable_reference_is_refused(api: Api, values: dict[str, Any]) -> None:
    refused = api("POST", "/mcp-servers", status=422, json=_server(**values))
    api("POST", "/mcp-servers", json=_server())
    also = api("PUT", "/mcp-servers/mcp-1", status=422, json=values)

    assert refused["error"]["code"] == also["error"]["code"] == "mcp_reference_invalid"


def test_a_personal_credential_cannot_get_into_a_shared_server(api: Api) -> None:
    env = {"API_KEY": "$credential:weather.token"}
    created = api("POST", "/mcp-servers", user=ROOT, status=422, json=_server(env=env, shared=True))
    api("POST", "/mcp-servers", user=ROOT, json=_server(env=env))
    published = api("PUT", "/mcp-servers/mcp-1", user=ROOT, status=422, json={"shared": True})

    for refused in (created, published):
        assert refused["error"]["code"] == "mcp_reference_shared_server"


def test_a_server_reports_why_it_does_not_run(api: Api) -> None:
    api("POST", "/mcp-servers", json=_server(env={"API_KEY": "$credential:weather.token"}))
    metadata = {
        "mcp_servers": [
            {
                "server_id": "mcp-1",
                "name": "Weather",
                "status": "failed",
                "value_issues": [
                    {
                        "field": "env.API_KEY",
                        "code": "value_not_found",
                        "message": "Credential weather does not exist.",
                        "severity": "error",
                    }
                ],
            }
        ]
    }

    async def report() -> None:
        async with api.state.session_factory() as session:
            await session.execute(
                update(ExecutorRow)
                .where(ExecutorRow.executor_id == "exec-1")
                .values(runtime_metadata=metadata)
            )
            await session.commit()

    api.run(report)
    [listed] = api("GET", "/mcp-servers")

    assert (
        listed["value_issues"]
        == api("GET", "/mcp-servers/mcp-1")["value_issues"]
        == [
            {
                "field": "env.API_KEY",
                "executor_id": "exec-1",
                "executor_name": "Workstation",
                "code": "value_not_found",
                "message": "Credential weather does not exist.",
                "severity": "error",
            }
        ]
    )


def test_every_change_of_a_stored_value_checks_the_running_servers(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[str | None] = []
    monkeypatch.setattr(api.state.mcp_value_watcher, "check_owner_soon", checked.append)
    credential = {
        "credential_id": "weather",
        "kind": "token",
        "label": "Weather",
        "payload": {"token": "value"},
    }

    api("POST", "/credentials", json=credential)
    api("POST", "/credentials/weather/revoke")
    api("DELETE", "/credentials/weather")
    api("POST", "/secrets", json={"name": "legacy", "value": "value"})
    api("DELETE", "/secrets/legacy")
    api("POST", "/credential-stores/home/enabled", json={"enabled": False})
    assert checked == [ALICE] * 6

    # A system secret can be used by servers of every owner.
    api(
        "POST",
        "/secrets",
        user=ROOT,
        json={"name": "shared", "value": "value", "scope": "system"},
    )
    assert checked[-1] is None
