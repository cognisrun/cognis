"""Federation in the real application: inactive deployments, routes, health and management."""

from __future__ import annotations

import asyncio
import json
import socket
import time
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from starlette.requests import Request

import cognis.api.app as app_module
import cognis.core.federation.service as service_module
from cognis.api.proxy import trusted_client_ip
from cognis.bootstrap import ensure_jwt_keypair, ensure_secrets_key, run_schema_bootstrap
from cognis.config import load_config
from cognis.core.federation.discovery import build_discovery_document
from cognis.core.federation.events import (
    EventKind,
    FederationEvent,
    ResourceMetadata,
    ResourceType,
)
from cognis.core.federation.identity import InstanceOrigin, canonicalize_origin, parse_handle
from cognis.core.federation.instances import ensure_instance
from cognis.core.federation.intake import RemoteChange
from cognis.core.federation.key_rotation import KeyRotator
from cognis.core.federation.key_source import DiscoveryRecord
from cognis.core.federation.keys import FederationKeySet
from cognis.core.federation.local import LocalInstance
from cognis.core.federation.outbox import OutboundEvent, enqueue_events
from cognis.core.federation.people import remember_person
from cognis.core.federation.tokens import RequestSigner
from cognis.core.federation.transport import (
    FederationHttpClient,
    FederationResponse,
    FederationUnreachableError,
)
from cognis.core.system_management import handle_system_management_tool
from cognis.runtime_context import RuntimeAccessContext
from cognis.settings_schema import normalize_setting_value
from cognis.store.database import create_engine
from cognis.store.federation_models import FederationInboundSyncRow, FederationOutboxRow
from cognis.store.federation_schema import (
    FEDERATION_CORE_TABLES,
    FEDERATION_DIRECTORY_TABLE,
    FEDERATION_HOME_LOGIN_TABLES,
    FEDERATION_SHARING_TABLES,
)
from cognis.store.models import (
    AgentGrantRow,
    CoordinationLeaseRow,
    DocumentUserGrant,
    ProjectGrantRow,
    SkillShareRow,
)
from cognis.store.queries import (
    create_agent,
    create_artifact_record,
    create_skill,
    create_user,
)
from tests.unit.federation_env import ALICE, HERE, A, B
from tests.unit.federation_sharing_env import metadata

DISCOVERY = "/.well-known/cognis-federation"
EVENTS = "/federation/v1/events"
RESOURCE = "/federation/v1/resources/grant/g-1"
ADMIN = "admin@example.com"
EVENT = {
    "event_id": "0123456789abcdef",
    "kind": "resource.updated",
    "resource_type": "grant",
    "resource_id": "g-1",
    "recipient": "alice",
    "version": 1,
}


class Sender:
    """Another instance, reduced to what it signs."""

    def __init__(self, origin: InstanceOrigin = A, key_set: FederationKeySet | None = None) -> None:
        self.local = LocalInstance(origin, key_set or FederationKeySet.generate())
        self._signer = RequestSigner(self.local)

    @property
    def record(self) -> DiscoveryRecord:
        document = build_discovery_document(
            origin=self.local.origin, key_set=self.local.key_set, software_version="1"
        )
        return DiscoveryRecord(document, int(time.time()))

    def send(
        self,
        client: TestClient,
        method: str,
        path: str,
        body: bytes | dict[str, Any] = b"",
        *,
        subject: str = "instance",
    ) -> Any:
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        token = self._signer.sign(
            audience=HERE,
            subject="instance" if subject == "instance" else parse_handle(subject),
            method=method,
            target=path,
            body=content,
        )
        return client.request(
            method, path, content=content, headers={"Authorization": f"Bearer {token}"}
        )


@pytest.fixture
def environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    monkeypatch.setenv("COGNIS_INTARIS_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("COGNIS_MNEMORY_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("COGNIS_PUBLIC_BASE_URL", HERE)
    return monkeypatch


@pytest.fixture
def client(environment: pytest.MonkeyPatch) -> Iterator[TestClient]:
    with TestClient(app_module.create_app()) as opened:

        async def seed() -> None:
            async with opened.app.state.session_factory() as session:
                await create_user(session, ADMIN, "Admin", "!", role="admin")
                await create_user(session, "alice@example.com", "Alice", "!")
                await session.commit()

        opened.portal.call(seed)
        yield opened


@pytest.fixture
def sender(client: TestClient) -> Sender:
    """An instance that this one already knows, so that nothing has to be fetched."""
    known = Sender()
    client.portal.call(client.app.state.federation.instances.replace, None, known.record)
    return known


def set_setting(client: TestClient, key: str, value: Any) -> Any:
    token = client.app.state.auth_provider.sign_access_token(ADMIN, None, "admin")
    return client.put(
        f"/api/v1/settings/federation.{key}",
        json={"value": value},
        headers={"Authorization": f"Bearer {token}"},
    )


def count(client: TestClient, table: Any) -> int:
    async def read() -> int:
        async with client.app.state.session_factory() as session:
            return await session.scalar(select(func.count()).select_from(table)) or 0

    return client.portal.call(read)


def manage(client: TestClient, action: str, *, email: str = ADMIN, **arguments: Any) -> Any:
    async def call() -> Any:
        return await handle_system_management_tool(
            name="manage_federation",
            arguments={"action": action, **arguments},
            deps=client.app.state.tool_router.system_management,
            access=RuntimeAccessContext(
                user_email=email, agent_id="primary", agent_owner_email=email
            ),
        )

    result = client.portal.call(call)
    return result if result.is_error else json.loads(result.output)


# --- An upgraded installation that has no federation key ---


def test_upgrade_with_external_crypto_and_no_key_stays_inert(
    environment: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = load_config()
    ensure_jwt_keypair(config)
    ensure_secrets_key(config)

    async def previous_release() -> None:
        """A database as the release before federation left it, with data."""
        engine = create_engine(config.database_url)
        await run_schema_bootstrap(engine)
        async with engine.begin() as connection:
            for table in reversed(
                (
                    *FEDERATION_CORE_TABLES,
                    *FEDERATION_SHARING_TABLES,
                    FEDERATION_DIRECTORY_TABLE,
                    *FEDERATION_HOME_LOGIN_TABLES,
                )
            ):
                await connection.execute(text(f"DROP TABLE {table}"))
            await connection.execute(
                text(
                    "INSERT INTO users (email, name, role, is_active, username, created_at, "
                    "updated_at) VALUES ('old@example.com', 'Old', 'user', true, 'old', "
                    "'2026-01-01', '2026-01-01')"
                )
            )
        await engine.dispose()

    asyncio.run(previous_release())
    environment.setenv("COGNIS_REQUIRE_EXTERNAL_CRYPTO", "true")
    lookups: list[str] = []
    resolve = socket.getaddrinfo

    def watch(host: Any, *args: Any, **kwargs: Any) -> Any:
        lookups.append(str(host))
        return resolve(host, *args, **kwargs)

    environment.setattr(socket, "getaddrinfo", watch)
    stranger = Sender()
    with TestClient(app_module.create_app()) as client:
        federation = client.app.state.federation

        async def pending_work() -> None:
            async with client.app.state.session_factory() as session:
                event = OutboundEvent(
                    instance_id=await ensure_instance(session, A),
                    kind=EventKind.RESOURCE_UPDATED,
                    resource_type=ResourceType.GRANT,
                    resource_id="g-1",
                    recipient="bob",
                    version=1,
                )
                await enqueue_events(session, [event])
                await session.commit()

        client.portal.call(pending_work)
        for method, path in (
            ("GET", DISCOVERY),
            ("GET", "/.well-known/webfinger?resource=acct%3Aold%40here.example.org"),
            ("POST", EVENTS),
            ("GET", RESOURCE),
            ("GET", "/federation/v1/directory"),
            ("GET", "/federation/v1/documents/x/definition"),
            ("GET", "/a2a/v1/agents/x/agent-card.json"),
            ("POST", "/a2a/v1/agents/x/message:send"),
        ):
            for response in (client.request(method, path), stranger.send(client, method, path)):
                assert response.status_code == 404, path
                assert "<html" not in response.text, path
        client.portal.call(asyncio.sleep, 1.5)

        assert federation.runtime is None
        assert not [host for host in lookups if "example.org" in host]
        assert count(client, FederationOutboxRow) == 1
        assert count(client, FederationInboundSyncRow) == 0

        async def leases() -> list[str]:
            async with client.app.state.session_factory() as session:
                return list(await session.scalars(select(CoordinationLeaseRow.resource_key)))

        # Not even what forgets old sign-ins: nobody can sign in from elsewhere without a key.
        running = [key for key in client.portal.call(leases) if "federation" in key]
        assert running == []
        health = client.get("/api/health").json()
        assert health["federation"] == {
            "active": False,
            "reason": "federation_key_missing",
            "home_login_origin": None,
        }
        assert client.get("/api/readyz").status_code == 200

        async def survivors() -> Any:
            async with client.app.state.session_factory() as session:
                return await session.scalar(
                    text("SELECT username FROM users WHERE email = 'old@example.com'")
                )

        assert client.portal.call(survivors) == "old"
    assert not (tmp_path / "keys" / "federation.json").exists()


@pytest.mark.parametrize(
    ("variable", "value", "reason"),
    [
        ("COGNIS_PUBLIC_BASE_URL", "http://localhost:8080", "no_public_https_origin"),
        ("COGNIS_FEDERATION_CA_FILE", "/nonexistent/ca.pem", "federation_ca_invalid"),
    ],
)
def test_an_unusable_deployment_names_its_problem(
    environment: pytest.MonkeyPatch, variable: str, value: str, reason: str
) -> None:
    environment.setenv(variable, value)
    with TestClient(app_module.create_app()) as client:
        assert client.get(DISCOVERY).status_code == 404
        health = client.get("/api/health").json()
        assert health["federation"] == {
            "active": False,
            "reason": reason,
            "home_login_origin": None,
        }


def test_health_answers_without_the_database(client: TestClient) -> None:
    assert client.get("/api/health").json()["federation"] == {
        "active": True,
        "reason": None,
        "home_login_origin": None,
    }

    async def gone() -> None:
        raise ConnectionRefusedError

    client.app.state.federation.policy.read = gone
    response = client.get("/api/health")
    assert (response.status_code, response.json()["federation"]) == (200, None)


# --- Routes ---


def test_discovery_publishes_this_instance(client: TestClient) -> None:
    response = client.get(DISCOVERY)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, max-age=3600"
    document = response.json()
    assert document["origin"] == HERE
    assert document["federation_api_versions"] == [1]
    assert document["endpoints"] == {"federation": "/federation/v1", "a2a": "/a2a/v1"}
    [key] = document["keys"]
    assert set(key) == {"kty", "crv", "x", "y", "kid", "use", "alg"}
    etag = response.headers["etag"]
    again = client.get(DISCOVERY, headers={"If-None-Match": etag})
    assert (again.status_code, again.content, again.headers["etag"]) == (304, b"", etag)


def test_an_event_is_accepted_whoever_it_is_for(client: TestClient, sender: Sender) -> None:
    answers = [
        sender.send(client, "POST", EVENTS, {**EVENT, "resource_id": name, "recipient": name})
        for name in ("alice", "nobody")
    ]
    assert [response.status_code for response in answers] == [202, 202]
    assert answers[0].json() == answers[1].json() == {"status": "accepted"}
    assert count(client, FederationInboundSyncRow) == 2


def test_an_invalid_event_is_refused_for_good(client: TestClient, sender: Sender) -> None:
    for body in (
        b"",
        b"[]",
        b'{"event_id": "0123456789abcdef"}',
        {**EVENT, "version": "1"},
        {**EVENT, "version": 0},
        {**EVENT, "version": 2**63},
        {**EVENT, "kind": "resource.deleted"},
        {**EVENT, "resource_type": "secret"},
        {**EVENT, "resource_id": "../users"},
        {**EVENT, "recipient": "alice@example.com"},
        {**EVENT, "recipient": None},
        {**EVENT, "kind": "profile.updated"},
        {**EVENT, "kind": "profile.updated", "resource_type": "profile"},
    ):
        response = sender.send(client, "POST", EVENTS, body)
        assert response.status_code == 400, body
        assert response.json()["error"]["code"] == "invalid_event"
    assert count(client, FederationInboundSyncRow) == 0


def test_every_failed_proof_gets_the_same_answer(client: TestClient, sender: Sender) -> None:
    # Another key under the ID that A publishes. An unknown ID would cause a fetch.
    forged = json.loads(FederationKeySet.generate().to_json())
    forged["active_kid"] = forged["keys"][0]["kid"] = sender.local.key_set.active_kid
    impostor = Sender(A, FederationKeySet.from_json(json.dumps(forged).encode()))
    body = json.dumps(EVENT).encode()
    signed = sender._signer.sign(
        audience=HERE, subject="instance", method="POST", target=EVENTS, body=body
    )
    bearer = {"Authorization": f"Bearer {signed}"}
    session = client.app.state.auth_provider.sign_access_token(ADMIN, None, "admin")
    refused = [
        client.post(EVENTS, content=body),
        client.post(EVENTS, content=body, headers={"Authorization": f"Bearer {session}"}),
        client.post(EVENTS, content=body + b" ", headers=bearer),
        client.post(EVENTS + "?x=1", content=body, headers=bearer),
        impostor.send(client, "POST", EVENTS, EVENT),
        sender.send(client, "POST", EVENTS, b"x" * 5000),
        # The resource endpoint answers people only.
        sender.send(client, "GET", RESOURCE),
    ]
    assert {response.status_code for response in refused} == {401}
    assert len({response.content for response in refused}) == 1
    assert count(client, FederationInboundSyncRow) == 0
    assert client.post(EVENTS, content=body, headers=bearer).status_code == 202


def test_a_sender_that_leaves_early_is_no_error_here(client: TestClient, sender: Sender) -> None:
    token = sender._signer.sign(
        audience=HERE, subject="instance", method="POST", target=EVENTS, body=b"{}"
    )
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": EVENTS,
        "raw_path": EVENTS.encode(),
        "query_string": b"",
        "headers": [(b"host", b"testserver"), (b"authorization", f"Bearer {token}".encode())],
        "client": ("203.0.113.10", 50000),
        "server": ("testserver", 443),
    }
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    # An unhandled exception leaves the application, for the server to log.
    client.portal.call(client.app, scope, receive, send)
    assert [message["status"] for message in sent if "status" in message] == [400]
    assert count(client, FederationInboundSyncRow) == 0


def test_settings_apply_to_the_next_request(client: TestClient, sender: Sender) -> None:
    def outcome() -> tuple[int, int, int]:
        return (
            client.get(DISCOVERY).status_code,
            sender.send(client, "POST", EVENTS, EVENT).status_code,
            sender.send(client, "GET", RESOURCE, subject="@bob@a.example.org").status_code,
        )

    normal = (200, 202, 404)
    refused = (200, 401, 401)
    assert outcome() == normal
    # Entered the way a person writes it.
    assert set_setting(client, "blocked_instances", ["https://A.Example.org:443"]).json()[
        "value"
    ] == [A]
    assert outcome() == refused
    set_setting(client, "blocked_instances", [])
    assert outcome() == normal
    set_setting(client, "mode", "allowlist")
    assert outcome() == refused
    set_setting(client, "trusted_instances", [A])
    assert outcome() == normal
    set_setting(client, "blocked_instances", [A])
    assert outcome() == refused
    set_setting(client, "mode", "off")
    assert outcome() == (404, 404, 404)
    assert client.get("/api/health").json()["federation"]["reason"] == "federation_disabled"


def test_a_person_reads_only_what_the_owner_tells_them(client: TestClient, sender: Sender) -> None:
    asked = []

    async def read(origin: InstanceOrigin, username: str, resource_id: str) -> Any:
        asked.append((origin, username, resource_id))
        if username != "bob":
            return None
        return ResourceMetadata(
            status="revoked",
            version=4,
            kind="document",
            title="Trip plan",
            owner_handle="@alice@here.example.org",
            owner_name="Alice",
            capabilities=[],
        )

    federation = client.app.state.federation

    def get(person: str, path: str = "/federation/v1/resources/profile/c-1") -> Any:
        return sender.send(client, "GET", path, subject=f"@{person}@a.example.org")

    without_reader = get("bob")
    federation.serve_resources(ResourceType.PROFILE, read)
    with pytest.raises(ValueError, match="already"):
        federation.serve_resources(ResourceType.PROFILE, read)
    assert get("bob").json() == {
        "status": "revoked",
        "version": 4,
        "kind": "document",
        "title": "Trip plan",
        "owner_handle": "@alice@here.example.org",
        "owner_name": "Alice",
        "capabilities": [],
    }
    assert get("bob").headers["cache-control"] == "no-store"
    stranger = get("mallory")
    assert asked == [(A, "bob", "c-1"), (A, "bob", "c-1"), (A, "mallory", "c-1")]
    others = [
        get("bob", f"/federation/v1/resources/{rest}")
        for rest in ("grant/c-1", "channel/c-1", "secret/c-1", "profile/a%2Fb", "profile/-x")
    ]
    for response in (without_reader, stranger, *others):
        assert (response.status_code, response.content) == (404, without_reader.content)
    assert len(asked) == 3


def test_rate_limits_count_proven_senders_apart(client: TestClient, sender: Sender) -> None:
    other = Sender(B)
    client.portal.call(client.app.state.federation.instances.replace, None, other.record)
    set_setting(client, "inbound_requests_per_minute", 4)
    set_setting(client, "principal_requests_per_minute", 2)

    def read(person: str) -> int:
        return sender.send(client, "GET", RESOURCE, subject=f"@{person}@a.example.org").status_code

    assert [read("bob") for _ in range(3)] == [404, 404, 429]
    # The fourth request of A, by someone else; then the instance is over its limit.
    assert [read("carol"), read("carol")] == [404, 429]
    limited = sender.send(client, "POST", EVENTS, EVENT)
    assert (limited.status_code, limited.json()["error"]["code"]) == (429, "rate_limited")
    # B is not affected, until their common address sent twice the limit.
    assert other.send(client, "POST", EVENTS, EVENT).status_code == 202
    assert [client.get(DISCOVERY).status_code for _ in range(2)] == [200, 429]


def test_fetches_for_strangers_are_limited_per_client_behind_the_proxy(
    environment: pytest.MonkeyPatch,
) -> None:
    environment.setenv("COGNIS_TRUSTED_PROXY_CIDRS", "10.0.0.0/8")
    fetched: list[str] = []

    async def fetch(self: Any, origin: InstanceOrigin) -> Any:
        fetched.append(origin)
        raise FederationUnreachableError

    environment.setattr(FederationHttpClient, "fetch_discovery", fetch)
    with TestClient(app_module.create_app(), client=("10.0.0.2", 50000)) as client:

        def strangers(address: str, first: int) -> int:
            before = len(fetched)
            for number in range(first, first + 15):
                stranger = Sender(canonicalize_origin(f"https://s{number}.example.org"))
                client.headers["X-Forwarded-For"] = f"192.0.2.{number}, {address}"
                assert stranger.send(client, "POST", EVENTS, EVENT).status_code == 401
            return len(fetched) - before

        assert strangers("198.51.100.7", 0) == 10
        assert strangers("198.51.100.7", 20) == 0
        # Someone else behind the same proxy has a budget of their own.
        assert strangers("198.51.100.8", 40) == 10


def test_the_old_agent_card_stubs_are_gone(client: TestClient) -> None:
    token = client.app.state.auth_provider.sign_access_token(ADMIN, None, "admin")
    headers = {"Authorization": f"Bearer {token}"}
    for path in ("/.well-known/agent.json", "/api/v1/agents/x/card"):
        assert client.get(path, headers=headers).status_code == 404
        assert path not in client.app.openapi()["paths"]


@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        ("198.51.100.7", ["203.0.113.9"], "198.51.100.7"),
        ("10.0.0.2", [], "10.0.0.2"),
        ("10.0.0.2", ["203.0.113.9"], "203.0.113.9"),
        # Only what a trusted proxy appended counts, also in a header line of its own.
        ("10.0.0.2", ["203.0.113.9, 198.51.100.7"], "198.51.100.7"),
        ("10.0.0.2", ["203.0.113.9", "198.51.100.7, 10.0.0.3"], "198.51.100.7"),
        ("10.0.0.2", ["203.0.113.9", "nonsense"], "10.0.0.2"),
        # What a client sent itself cannot hide the address that the proxy saw.
        ("10.0.0.2", ["nonsense, 198.51.100.7"], "198.51.100.7"),
        ("10.0.0.2", ["nonsense", "198.51.100.7, 10.0.0.3"], "198.51.100.7"),
        ("10.0.0.2", ["10.0.0.4, 10.0.0.3"], "10.0.0.4"),
        ("testclient", ["203.0.113.9"], "testclient"),
    ],
)
def test_the_client_address_is_the_one_that_trusted_proxies_saw(
    peer: str, forwarded: list[str], expected: str
) -> None:
    class App:
        class state:  # noqa: N801
            class config:  # noqa: N801
                trusted_proxy_cidrs = ("10.0.0.0/8",)

    request = Request(
        {
            "type": "http",
            "app": App,
            "client": (peer, 1),
            "headers": [(b"x-forwarded-for", value.encode()) for value in forwarded],
        }
    )
    assert trusted_client_ip(request) == expected


# --- Settings and management ---


def test_instance_lists_are_stored_in_canonical_form() -> None:
    entered = ["https://B\u00fccher.example.org", "https://a.example.org:443", A]
    assert normalize_setting_value("federation.trusted_instances", entered) == [
        "https://xn--bcher-kva.example.org",
        A,
    ]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("mode", "closed"),
        ("trusted_instances", "https://a.example.org"),
        ("trusted_instances", ["a.example.org"]),
        ("blocked_instances", ["http://a.example.org"]),
        ("blocked_instances", ["https://a.example.org/path"]),
        ("blocked_instances", [1]),
        ("inbound_requests_per_minute", 0),
        ("principal_requests_per_minute", "many"),
    ],
)
def test_unusable_settings_are_refused(client: TestClient, key: str, value: Any) -> None:
    assert set_setting(client, key, value).status_code == 400


def test_a_refused_address_is_named_and_explained(client: TestClient) -> None:
    response = set_setting(client, "trusted_instances", [A, "http://b.example.org"])
    assert response.json()["error"]["message"] == (
        '"http://b.example.org" is not a valid instance address. '
        "The origin must start with https://. "
        "Use one like https://cognis.example.org, without a path or trailing slash."
    )


def test_an_administrator_manages_federation_with_the_tool(
    client: TestClient, sender: Sender
) -> None:
    status = manage(client, "status")
    assert (status["active"], status["reason"], status["mode"]) == (True, None, "open")
    assert (status["origin"], status["known_instances"]) == (HERE, 1)
    assert status["active_key_id"] in status["key_ids"]
    [listed] = manage(client, "list_instances")
    assert (listed["origin"], listed["active"], listed["blocked"]) == (A, True, False)
    detail = manage(client, "instance_detail", origin="https://A.example.org")
    assert detail["key_ids"] == [sender.local.key_set.active_kid]
    assert (detail["software_version"], detail["federation_api_versions"]) == ("1", [1])

    preview = manage(client, "block", origin=A, preview=True)
    assert preview is not None
    assert manage(client, "status")["blocked_instances"] == []
    manage(client, "block", origin="https://a.example.org:443")
    manage(client, "block", origin=B)
    assert manage(client, "status")["blocked_instances"] == [A, B]
    assert sender.send(client, "POST", EVENTS, EVENT).status_code == 401
    manage(client, "unblock", origin=A)
    assert sender.send(client, "POST", EVENTS, EVENT).status_code == 202
    manage(client, "trust", origin=A)
    assert manage(client, "instance_detail", origin=A)["trusted"] is True
    manage(client, "untrust", origin=A)
    manage(client, "set_mode", mode="off")
    status = manage(client, "status")
    assert (status["active"], status["reason"]) == (False, "federation_disabled")
    assert (status["trusted_instances"], status["intake_backlog"]) == ([], 1)

    assert manage(client, "instance_detail", origin="https://c.example.org").is_error
    assert manage(client, "block", origin="not an origin").is_error
    assert manage(client, "set_mode", mode="closed").is_error


def test_only_an_administrator_manages_federation(client: TestClient) -> None:
    for action, arguments in (("status", {}), ("block", {"origin": A}), ("rotate_key", {})):
        assert manage(client, action, email="alice@example.com", **arguments).is_error
    status = manage(client, "status")
    assert (status["blocked_instances"], len(status["key_ids"])) == ([], 1)


def key_file(data_dir: Path) -> Any:
    return json.loads((data_dir / "keys" / "federation.json").read_bytes())


def add_administrator(client: TestClient) -> None:
    async def seed() -> None:
        async with client.app.state.session_factory() as session:
            await create_user(session, ADMIN, "Admin", "!", role="admin")
            await session.commit()

    client.portal.call(seed)


def test_a_key_rotation_goes_on_after_a_restart(
    environment: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ahead = 0
    clock = partial(KeyRotator, clock=lambda: time.time() + ahead)
    environment.setattr(service_module, "KeyRotator", clock)

    def published(client: TestClient) -> tuple[list[str], str]:
        response = client.get(DISCOVERY)
        return [key["kid"] for key in response.json()["keys"]], response.headers["etag"]

    with TestClient(app_module.create_app()) as client:
        add_administrator(client)
        [old], etag = published(client)
        preview = manage(client, "rotate_key", preview=True)
        assert (preview["preview"], preview["started"]) == (True, False)
        assert "66 minutes" in preview["message"]
        assert published(client) == ([old], etag)

        started = manage(client, "rotate_key")
        assert started["started"] is True
        (first, new), changed = published(client)
        assert (first, started["active_key_id"], started["key_ids"]) == (old, old, [old, new])
        assert changed != etag
        rotation = manage(client, "status")["key_rotation"]
        assert rotation == started["key_rotation"]
        assert (rotation["stage"], rotation["automatic"]) == ("published", True)
        assert new in rotation["next_step"]
        assert rotation["next_step_at"]

        again = manage(client, "rotate_key")
        assert again["started"] is False
        assert "running already" in again["message"]
        assert published(client) == ([old, new], changed)
        secrets = [key["d"] for key in key_file(tmp_path)["keys"]]
        for answer in (preview, started, again):
            assert not [secret for secret in secrets if secret in json.dumps(answer)]

    ahead = 24 * 3600
    with TestClient(app_module.create_app()) as client:
        # Nobody asks for it: the loop takes the step soon after the start.
        for _ in range(100):
            status = manage(client, "status")
            if status["active_key_id"] == new:
                break
            client.portal.call(asyncio.sleep, 0.1)
        assert (status["active_key_id"], status["key_ids"]) == (new, [old, new])
        assert status["key_rotation"]["stage"] == "switched"


def test_a_key_from_deployment_secrets_is_rotated_by_hand(
    environment: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = load_config()
    ensure_jwt_keypair(config)
    ensure_secrets_key(config)
    path = config.federation_keys_path
    # The record of a rotation that is due. Outside Cognis's own files it means nothing.
    path.write_bytes(FederationKeySet.generate().publish_new_key().start_wait(0).to_json())
    old, new = [key["kid"] for key in key_file(tmp_path)["keys"]]
    content = path.read_bytes()
    environment.setenv("COGNIS_REQUIRE_EXTERNAL_CRYPTO", "true")
    with TestClient(app_module.create_app()) as client:
        add_administrator(client)
        refused = manage(client, "rotate_key")
        assert refused.is_error
        error = json.loads(refused.output)
        assert error["code"] == "federation_key_external"
        assert "set `active_kid` to the new key" in error["message"]
        status = manage(client, "status")
        assert (status["active_key_id"], status["key_ids"]) == (old, [old, new])
        assert status["key_rotation"] == {
            "stage": "published",
            "automatic": False,
            "next_step": f"Set active_kid to {new}, when every controller has published that key "
            "for 66 minutes.",
            "next_step_at": None,
        }
        client.portal.call(asyncio.sleep, 1)

        async def leases() -> list[str]:
            async with client.app.state.session_factory() as session:
                return list(await session.scalars(select(CoordinationLeaseRow.resource_key)))

        held = client.portal.call(leases)
        assert [key for key in held if "federation-outbox" in key]
        assert not [key for key in held if "rotation" in key]
    assert path.read_bytes() == content


def test_only_an_administrator_reads_the_federation_status(client: TestClient) -> None:
    def read(email: str, role: str) -> Any:
        token = client.app.state.auth_provider.sign_access_token(email, None, role)
        return client.get("/api/v1/system/federation", headers={"Authorization": f"Bearer {token}"})

    assert client.get("/api/v1/system/federation").status_code == 401
    assert read("alice@example.com", "user").status_code == 403
    set_setting(client, "blocked_instances", ["https://A.Example.org:443"])
    assert read(ADMIN, "admin").json() == {
        "active": True,
        "reason": None,
        "mode": "open",
        "origin": HERE,
        "trusted_instances": [],
        "blocked_instances": [A],
        "access_keys_enabled": True,
    }
    set_setting(client, "mode", "off")
    status = read(ADMIN, "admin").json()
    assert (status["active"], status["reason"], status["mode"]) == (
        False,
        "federation_disabled",
        "off",
    )


def test_retry_ends_the_backoff(client: TestClient, sender: Sender) -> None:
    async def fail() -> None:
        async with client.app.state.session_factory() as session:
            for lane in ("outbox", "intake"):
                await session.execute(
                    text(
                        f"UPDATE federation_instances SET {lane}_failures = 3, "
                        f"{lane}_retry_at = '2099-01-01 00:00:00+00:00', "
                        "last_error = 'unreachable'"
                    )
                )
            await session.commit()

    client.portal.call(fail)
    before = manage(client, "instance_detail", origin=A)
    assert (before["outbox_failures"], before["last_error"]) == (3, "unreachable")
    assert before["outbox_retry_at"].startswith("2099")
    after = manage(client, "retry_delivery", origin=A)
    for lane in ("outbox", "intake"):
        assert (after[f"{lane}_failures"], after[f"{lane}_retry_at"]) == (0, None)


# --- Sharing: what other instances call, and what people here call ---


def api(client: TestClient, method: str, path: str, *, email: str = ALICE, **options: Any) -> Any:
    token = client.app.state.auth_provider.sign_access_token(email, None, "user")
    return client.request(method, path, headers={"Authorization": f"Bearer {token}"}, **options)


def test_other_instances_read_profiles_and_decline_grants(
    client: TestClient, sender: Sender
) -> None:
    bob = "@bob@a.example.org"
    found = sender.send(client, "GET", "/federation/v1/profiles/alice")
    assert found.json() == {
        "handle": "@alice@here.example.org",
        "display_name": "Alice",
        "bio": None,
        "avatar": False,
        "short_handle": None,
        "version": 1,
    }
    assert found.headers["cache-control"] == "no-store"
    assert "alice@example.com" not in found.text
    api(client, "PATCH", "/api/auth/me", json={"federation_discoverable": False})
    unknown = [
        sender.send(client, method, f"/federation/v1/{path}", subject=subject)
        for method, path, subject in (
            ("GET", "profiles/alice", "instance"),
            ("GET", "profiles/nobody", "instance"),
            ("GET", "profiles/%00", "instance"),
            ("GET", "profiles/alice/avatar", "instance"),
            ("POST", "grants/fgr_unknown/decline", bob),
            ("POST", "grants/%00/decline", bob),
        )
    ]
    assert {(answer.status_code, answer.content) for answer in unknown} == {
        (404, unknown[0].content)
    }
    # Only a person declines, never an instance on their behalf.
    decline = "/federation/v1/grants/fgr_1/decline"
    assert sender.send(client, "POST", decline).status_code == 401
    assert client.post(decline).status_code == 401


def test_anybody_may_ask_which_person_an_address_names(client: TestClient) -> None:
    def ask(query: str) -> Any:
        return client.get(f"/.well-known/webfinger{query}")

    alice = "?resource=acct%3Aalice%40here.example.org"
    found = ask(alice)
    assert (found.status_code, found.json()) == (
        200,
        {
            "subject": "acct:alice@here.example.org",
            "links": [
                {"rel": "https://cognis.run/ns/federation", "href": "https://here.example.org"}
            ],
        },
    )
    assert found.headers["content-type"] == "application/jrd+json"
    assert found.headers["cache-control"] == "no-store"
    assert "access-control-allow-origin" not in found.headers

    short = "?resource=acct:alice@example.org"
    unknown = ask("?resource=acct:nobody@here.example.org")
    assert ask(short).content == unknown.content
    changed = api(client, "PATCH", "/api/auth/me", json={"short_handle": "@alice@example.org"})
    assert changed.json()["short_handle"] == "@alice@example.org"
    assert ask(short).json() == found.json()
    set_setting(client, "blocked_instances", ["https://example.org"])
    refused = [
        ask(query)
        for query in (
            short,
            "",
            "?resource=",
            f"{alice}&resource=acct:alice@here.example.org",
            "?resource=alice@example.com",
            "?resource=acct:alice@example.com",
            "?resource=acct:%00@here.example.org",
            "?resource=acct:admin@example.com",
        )
    ]
    assert ask(alice).status_code == 200
    api(client, "PATCH", "/api/auth/me", json={"federation_discoverable": False})
    refused.append(ask(alice))
    api(client, "PATCH", "/api/auth/me", json={"federation_discoverable": True})
    set_setting(client, "mode", "allowlist")
    refused.append(ask(alice))
    set_setting(client, "mode", "off")
    refused.append(ask(alice))
    for answer in refused:
        assert (answer.status_code, answer.content) == (404, unknown.content)
        assert dict(answer.headers) == dict(unknown.headers)


def test_webfinger_is_rate_limited_whoever_is_asked_for(client: TestClient) -> None:
    set_setting(client, "inbound_requests_per_minute", 2)
    statuses = [
        client.get(f"/.well-known/webfinger?resource=acct:{name}@here.example.org").status_code
        for name in ("alice", "nobody", "alice", "nobody", "alice", "nobody")
    ]
    assert statuses == [200, 404, 200, 404, 429, 429]


def test_a_trusted_instance_reads_the_directory(client: TestClient, sender: Sender) -> None:
    path = "/federation/v1/directory"
    api(client, "PATCH", "/api/auth/me", json={"federation_listed": True, "bio": "Tea"})
    unknown = sender.send(client, "GET", "/federation/v1/profiles/nobody")
    # Without trust it looks like a Cognis that has no directory.
    refused = sender.send(client, "GET", path)
    assert (refused.status_code, refused.content) == (404, unknown.content)
    set_setting(client, "trusted_instances", [A])
    page = sender.send(client, "GET", path)
    assert page.headers["cache-control"] == "no-store"
    assert page.json() == {
        "people": [
            {
                "handle": "@alice@here.example.org",
                "display_name": "Alice",
                "bio": "Tea",
                "avatar": False,
                "short_handle": None,
                "version": 2,
            }
        ],
        "more": False,
    }
    assert sender.send(client, "GET", f"{path}?after=alice").json()["people"] == []
    assert client.get(path).status_code == 401
    detail = manage(client, "instance_detail", origin=A)
    assert (detail["directory_read_at"], detail["directory_people"]) == (None, 0)
    api(client, "PATCH", "/api/auth/me", json={"federation_listed": False})
    assert sender.send(client, "GET", path).json() == {"people": [], "more": False}


def test_a_person_sets_up_a_short_handle_with_the_api(
    client: TestClient, environment: pytest.MonkeyPatch
) -> None:
    asked = []

    async def nobody(self: Any, origin: str, method: str, target: str, **_: Any) -> Any:
        asked.append(origin)
        return FederationResponse(404, httpx.Headers(), b"")

    environment.setattr(FederationHttpClient, "request", nobody)
    path = "/api/v1/federation/short-handle"
    assert client.get(path).status_code == 401
    assert (api(client, "GET", path).json(), asked) == (None, [])

    def patch(value: Any) -> Any:
        return api(client, "PATCH", "/api/auth/me", json={"short_handle": value})

    for value in ("alice", "@alice@here.example.org"):
        refused = patch(value)
        assert (refused.status_code, refused.json()["error"]["code"]) == (422, "validation_error")
    saved = patch("Alice@Example.org").json()
    assert (saved["short_handle"], saved["username_locked_at"] is not None) == (
        "@alice@example.org",
        True,
    )
    check = api(client, "GET", path).json()
    assert (check["state"], asked) == ("not_found", ["https://example.org"])
    set_setting(client, "mode", "off")
    for refused in (patch("@alice@example.org"), api(client, "GET", path)):
        assert (refused.status_code, refused.json()["error"]["code"]) == (
            409,
            "federation_inactive",
        )
    # Other fields stay editable, and the claim can be dropped.
    assert api(client, "PATCH", "/api/auth/me", json={"bio": "Tea"}).status_code == 200
    assert patch(None).json()["short_handle"] is None


def test_a_person_manages_what_arrived_with_the_api(
    client: TestClient, environment: pytest.MonkeyPatch
) -> None:
    sharing = client.app.state.federation_sharing
    environment.setattr(sharing.people, "meet", AsyncMock())

    async def arrive(number: int) -> str:
        ids = {}
        async with client.app.state.session_factory() as session:
            ids[A] = await ensure_instance(session, A)
            await session.commit()
        event = FederationEvent(
            event_id=f"event-{number}-0123456789",
            kind=EventKind.RESOURCE_UPDATED,
            resource_type=ResourceType.GRANT,
            resource_id=f"g-{number}",
            recipient="alice",
            version=1,
        )
        assert await client.app.state.federation.intake.accept(A, event)
        async with client.app.state.session_factory() as session:
            generation = await session.scalar(
                select(FederationInboundSyncRow.generation).where(
                    FederationInboundSyncRow.resource_id == f"g-{number}"
                )
            )
        item_id = await sharing.incoming.receive(
            RemoteChange(
                instance_id=ids[A],
                origin=A,
                kind=EventKind.RESOURCE_UPDATED,
                resource_type=ResourceType.GRANT,
                resource_id=f"g-{number}",
                version=1,
                generation=generation,
                recipient_email=ALICE,
                resource=ResourceMetadata.model_validate(metadata()),
            )
        )
        assert item_id is not None
        return str(item_id)

    first, second = client.portal.call(arrive, 1), client.portal.call(arrive, 2)
    base = "/api/v1/federation"
    listed = api(client, "GET", f"{base}/items", params={"status": ["pending", "declined"]}).json()
    assert {item["item_id"] for item in listed["items"]} == {first, second}
    assert api(client, "GET", f"{base}/items", params={"status": "new"}).status_code == 422
    assert api(client, "GET", f"{base}/items", email=ADMIN).json()["items"] == []
    accept = f"{base}/items/{first}/accept"
    assert client.post(accept).status_code == 401
    refused = api(client, "POST", accept, email=ADMIN)
    assert (refused.status_code, refused.json()["error"]["code"]) == (404, "not_found")
    assert api(client, "POST", accept).json()["status"] == "accepted"
    assert api(client, "POST", f"{base}/items/{second}/decline").json()["status"] == "declined"
    blocked = api(client, "POST", f"{base}/items/{first}/decline", json={"block": "instance"})
    assert blocked.json()["status"] == "declined"
    [block] = api(client, "GET", f"{base}/blocks").json()
    assert (block["person"], block["instance"]) == (None, "a.example.org")
    assert api(client, "DELETE", f"{base}/blocks/{block['block_id']}").json() == {"ok": True}
    invalid = api(client, "POST", f"{base}/blocks", json={"target": "@bob"})
    assert (invalid.status_code, invalid.json()["error"]["code"]) == (422, "validation_error")
    inbox = api(client, "GET", "/api/v1/inbox").json()["items"]
    assert [entry["kind"] for entry in inbox] == ["federation.share.received"] * 2

    # Who has an account here keeps being named by their address.
    people = api(client, "GET", f"{base}/people", params={"query": ADMIN}).json()
    assert people == {"people": [], "lookup": None, "local_username": None}


def test_local_shares_refuse_people_on_other_instances(client: TestClient) -> None:
    """Neither a handle nor a reference is ever taken for the email of an account."""
    bob = "@bob@a.example.org"

    async def seed() -> dict[str, str]:
        async with client.app.state.session_factory() as session:
            await create_user(session, "bob@a.example.org", "Confusable", "!")
            person = await remember_person(session, await ensure_instance(session, A), "bob")
            await create_agent(
                session,
                agent_id="helper",
                owner_email=ALICE,
                name="Helper",
                status="active",
                execution={"executor_id": "synthetic"},
            )
            skill = await create_skill(
                session, name="pruning", instructions="Cut in winter.", owner_email=ALICE
            )
            await create_artifact_record(
                session,
                artifact_id="art_notes",
                owner_email=ALICE,
                namespace="artifacts",
                object_id="art_notes",
                filename="notes.txt",
                purpose="artifact_write",
                kind="file",
                mime_type="text/plain",
                size_bytes=1,
                status="saved",
            )
            await session.commit()
            return {
                "person": person.principal_id,
                "skill": skill.skill_id,
            }

    ids = client.portal.call(seed)
    for person in (bob, ids["person"]):
        for method, path, body in (
            (
                "POST",
                f"/api/v1/skills/{ids['skill']}/shares",
                {"audience_type": "user", "audience_id": person},
            ),
            (
                "POST",
                "/api/v1/channels/contacts",
                {"channel_type": "signal", "sender_id": "x", "user_email": person},
            ),
        ):
            refused = api(client, method, path, json=body)
            assert refused.status_code == 422, (path, refused.text)
            error = refused.json().get("error") or refused.json()["detail"]
            assert error["code"] == "remote_person_unsupported", path
    # A document can be shared with them, but still not with the account that looks alike.
    shared = api(
        client,
        "PUT",
        "/api/v1/library/items/artifact/art_notes/people",
        json={"principal_email": ids["person"], "expected_version": 0},
    ).json()
    assert shared["items"] == []
    assert [entry["person"]["handle"] for entry in shared["remote"]] == [bob]
    # An agent can be shared with them, which is no share with an account either.
    shares = "/api/v1/agents/helper/shares"
    share = api(client, "POST", shares, json={"grantee_email": ids["person"]})
    assert (share.status_code, share.json()["grantee_type"]) == (201, "remote_person")
    assert share.json()["grantee_handle"] == bob
    for table in (AgentGrantRow, ProjectGrantRow, SkillShareRow, DocumentUserGrant):
        assert count(client, table) == 0
