"""REST behaviour of vault connections and of the user-only Bitwarden account credential."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cognis.api.app import create_app
from cognis.core.credential_grants import grant_credential_to_agent
from cognis.store.models import CredentialRow
from cognis.store.queries import create_agent, create_user, get_agent

ALICE = "alice@example.org"
BOB = "bob@example.org"
ACCOUNT = {
    "email": "vault-owner@example.org",
    "client_id": "user.0000",
    "client_secret": "client-secret-value",
    "master_password": "master-password-value",
}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[TestClient]:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as test_client:

        async def seed() -> None:
            async with test_client.app.state.session_factory() as session:  # type: ignore[attr-defined]
                hasher = test_client.app.state.password_hasher  # type: ignore[attr-defined]
                for email in (ALICE, BOB):
                    await create_user(
                        session,
                        email=email,
                        name=email,
                        password_hash=hasher.hash("password123"),
                        role="user",
                    )
                await create_agent(
                    session, agent_id="agent-1", owner_email=ALICE, name="A", status="draft"
                )
                await create_agent(session, agent_id="agent-bob", owner_email=BOB, name="B")
                await session.commit()

        test_client.portal.call(seed)  # type: ignore[union-attr]
        yield test_client


def _headers(client: TestClient, email: str = ALICE) -> dict[str, str]:
    token = client.app.state.auth_provider.sign_access_token(  # type: ignore[attr-defined]
        email, email.split("@")[0].title(), "user"
    )
    return {"Authorization": f"Bearer {token}"}


def _account(client: TestClient, credential_id: str = "vault", email: str = ALICE, **extra: Any):
    return client.post(
        "/api/v1/credentials",
        headers=_headers(client, email),
        json={
            "credential_id": credential_id,
            "kind": "bitwarden_account",
            "label": f"Account {credential_id}",
            "payload": dict(ACCOUNT),
            **extra,
        },
    )


def _create(client: TestClient, email: str = ALICE, **overrides: Any):
    body = {"name": "Home", "credential_id": "vault", "server": "bitwarden_eu", **overrides}
    return client.post("/api/v1/credential-stores", headers=_headers(client, email), json=body)


def test_the_account_credential_never_returns_its_values(client: TestClient) -> None:
    created = _account(client)
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["kind"] == "bitwarden_account"
    assert body["field_names"] == sorted(ACCOUNT)
    listed = client.get("/api/v1/credentials", headers=_headers(client))
    for response in (
        created,
        listed,
        client.get("/api/v1/credentials/vault", headers=_headers(client)),
    ):
        for value in ACCOUNT.values():
            assert value not in response.text


def test_the_account_credential_cannot_be_agent_scoped_or_granted(client: TestClient) -> None:
    scoped = _account(client, scope="agent", agent_id="agent-1")
    assert scoped.status_code == 400
    assert scoped.json()["error"]["code"] == "credential_invalid_scope"
    # A user-scoped one naming an agent would grant it: refused the same way.
    granted = _account(client, agent_id="agent-1")
    assert granted.status_code == 400
    assert client.get("/api/v1/credentials/vault", headers=_headers(client)).status_code == 404

    incomplete = client.post(
        "/api/v1/credentials",
        headers=_headers(client),
        json={
            "credential_id": "vault",
            "kind": "bitwarden_account",
            "label": "Vault",
            "payload": {"email": "x@example.org"},
        },
    )
    assert incomplete.status_code == 400
    assert incomplete.json()["error"]["code"] == "credential_invalid_payload"


def test_agent_routes_refuse_to_allow_the_account(client: TestClient) -> None:
    assert _account(client).status_code == 200

    updated = client.put(
        "/api/v1/agents/agent-1",
        headers=_headers(client),
        json={"permissions": {"allowed_credentials": ["vault"]}},
    )
    assert updated.status_code == 400, updated.text
    assert "cannot be assigned to an agent" in updated.json()["error"]["message"]

    async def allowed() -> list[str]:
        async with client.app.state.session_factory() as session:  # type: ignore[attr-defined]
            agent = await get_agent(session, "agent-1")
            assert agent is not None
            return list((agent.permissions or {}).get("allowed_credentials") or [])

    assert client.portal.call(allowed) == []  # type: ignore[union-attr]
    for value in ACCOUNT.values():
        assert value not in updated.text


def test_connection_lifecycle_over_rest(client: TestClient) -> None:
    assert _account(client).status_code == 200
    created = _create(client)
    assert created.status_code == 200, created.text
    body = created.json()
    cid = body["connection_id"]
    assert cid.startswith("csc_")
    assert (body["server"], body["base_url"], body["revision"], body["enabled"]) == (
        "bitwarden_eu",
        None,
        1,
        True,
    )
    assert body["credential_label"] == "Account vault"
    for value in ACCOUNT.values():
        assert value not in created.text

    assert [
        c["connection_id"]
        for c in client.get("/api/v1/credential-stores", headers=_headers(client)).json()
    ] == [cid]
    assert client.get(f"/api/v1/credential-stores/{cid}", headers=_headers(client)).json() == body

    patched = client.patch(
        f"/api/v1/credential-stores/{cid}",
        headers=_headers(client),
        json={"server": "custom", "base_url": "https://vault.example.org/"},
    )
    assert patched.status_code == 200, patched.text
    assert (patched.json()["server"], patched.json()["base_url"], patched.json()["revision"]) == (
        "custom",
        "https://vault.example.org",
        2,
    )
    cleared = client.patch(
        f"/api/v1/credential-stores/{cid}",
        headers=_headers(client),
        json={"server": "bitwarden_us", "base_url": None},
    )
    assert (cleared.json()["base_url"], cleared.json()["revision"]) == (None, 3)

    disabled = client.post(
        f"/api/v1/credential-stores/{cid}/enabled",
        headers=_headers(client),
        json={"enabled": False},
    )
    assert (disabled.json()["enabled"], disabled.json()["revision"]) == (False, 4)

    assert client.delete(f"/api/v1/credential-stores/{cid}", headers=_headers(client)).json() == {
        "ok": True
    }
    assert (
        client.get(f"/api/v1/credential-stores/{cid}", headers=_headers(client)).status_code == 404
    )


def test_only_the_owner_opens_a_connection_for_changes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.unit.vaultwarden_fake import COLLECTION_ID, COLLECTION_NAME

    server = _fake_vault(client, monkeypatch)
    _vault_account(client)
    assert _account(client).status_code == 200
    created = _create(
        client, credential_id="fake", server="custom", base_url="https://vault.example.org"
    ).json()
    url = f"/api/v1/credential-stores/{created['connection_id']}"
    assert (created["read_only"], created["new_items_collection_id"]) == (True, None)

    def listed() -> list[dict[str, Any]]:
        return client.get(f"{url}/items", headers=_headers(client)).json()["collections"]

    def patch(email: str = ALICE, **values: Any) -> Any:
        return client.patch(url, headers=_headers(client, email), json=values)

    collection = {"collection_id": COLLECTION_ID, "name": COLLECTION_NAME, "writable": True}
    assert listed() == [collection]
    assert patch(BOB, read_only=False).status_code == 404

    opened = patch(read_only=False, new_items_collection_id=COLLECTION_ID).json()
    assert (opened["read_only"], opened["new_items_collection_id"]) == (False, COLLECTION_ID)
    assert opened["revision"] == 2
    # A change of something else keeps both settings, and repeating it changes nothing.
    for _ in range(2):
        renamed = patch(name="Team vault", read_only=False).json()
        assert (renamed["read_only"], renamed["new_items_collection_id"], renamed["revision"]) == (
            False,
            COLLECTION_ID,
            3,
        )
    # The collections of another vault are others.
    assert patch(credential_id="vault").json()["new_items_collection_id"] is None
    kept = patch(credential_id="fake", new_items_collection_id=COLLECTION_ID).json()
    assert kept["new_items_collection_id"] == COLLECTION_ID
    assert patch(new_items_collection_id=None).json()["new_items_collection_id"] is None
    invalid = patch(new_items_collection_id="a\nb")
    assert (invalid.status_code, invalid.json()["error"]["code"]) == (400, "validation_error")
    closed = patch(read_only=True).json()
    assert closed["read_only"] is True
    assert server.writes == []


def test_errors_are_typed_400_404_409(client: TestClient) -> None:
    assert _account(client).status_code == 200
    first = _create(client)

    duplicate = _create(client)
    assert (duplicate.status_code, duplicate.json()["error"]["code"]) == (409, "name_conflict")
    insecure = _create(client, name="Other", server="custom", base_url="http://vault.example.org")
    assert (insecure.status_code, insecure.json()["error"]["code"]) == (400, "validation_error")
    wrong = _create(client, name="Other", credential_id="missing")
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (400, "invalid_credential")
    unknown_server = _create(client, name="Other", server="elsewhere")
    assert (unknown_server.status_code, unknown_server.json()["error"]["code"]) == (
        400,
        "validation_error",
    )
    missing = client.get("/api/v1/credential-stores/csc_missing", headers=_headers(client))
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "not_found")
    assert first.status_code == 200


def test_another_user_gets_not_found(client: TestClient) -> None:
    assert _account(client).status_code == 200
    cid = _create(client).json()["connection_id"]
    bob = _headers(client, BOB)

    assert client.get("/api/v1/credential-stores", headers=bob).json() == []
    assert client.get(f"/api/v1/credential-stores/{cid}", headers=bob).status_code == 404
    assert (
        client.patch(
            f"/api/v1/credential-stores/{cid}", headers=bob, json={"name": "Mine"}
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/credential-stores/{cid}/enabled", headers=bob, json={"enabled": False}
        ).status_code
        == 404
    )
    assert client.delete(f"/api/v1/credential-stores/{cid}", headers=bob).status_code == 404
    # Alice's account credential is invisible to Bob as a connection target too.
    stolen = _create(client, BOB, name="Stolen")
    assert (stolen.status_code, stolen.json()["error"]["code"]) == (400, "invalid_credential")
    assert (
        client.get(f"/api/v1/credential-stores/{cid}", headers=_headers(client)).status_code == 200
    )


def test_a_referenced_account_credential_cannot_be_deleted_or_revoked(client: TestClient) -> None:
    assert _account(client).status_code == 200
    cid = _create(client).json()["connection_id"]

    deleted = client.delete("/api/v1/credentials/vault", headers=_headers(client))
    assert (deleted.status_code, deleted.json()["error"]["code"]) == (
        409,
        "credential_in_use_by_store",
    )
    assert "Home" in deleted.json()["error"]["message"]
    revoked = client.post("/api/v1/credentials/vault/revoke", headers=_headers(client))
    assert (revoked.status_code, revoked.json()["error"]["code"]) == (
        409,
        "credential_in_use_by_store",
    )
    # A new version replaces the values.
    assert _account(client).json()["version"] == 2

    assert (
        client.delete(f"/api/v1/credential-stores/{cid}", headers=_headers(client)).status_code
        == 200
    )
    assert client.delete("/api/v1/credentials/vault", headers=_headers(client)).status_code == 200


def test_deleting_a_connection_with_links_needs_remove_links(client: TestClient) -> None:
    assert _account(client).status_code == 200
    cid = _create(client).json()["connection_id"]

    async def link() -> None:
        async with client.app.state.session_factory() as session:  # type: ignore[attr-defined]
            for credential_id in ("mail", "bank"):
                session.add(
                    CredentialRow(
                        row_id=f"credrow_{credential_id}",
                        credential_id=credential_id,
                        user_email=ALICE,
                        kind="username_password",
                        label=credential_id,
                        encrypted_payload=b"x",
                        source="vaultwarden",
                        external_ref={"connection_id": cid, "item_id": f"item-{credential_id}"},
                    )
                )
            await session.flush()
            await grant_credential_to_agent(
                session, agent_id="agent-1", credential_id="mail", owner_email=ALICE
            )
            await session.commit()

    client.portal.call(link)  # type: ignore[union-attr]
    assert (
        client.get(f"/api/v1/credential-stores/{cid}", headers=_headers(client)).json()[
            "link_count"
        ]
        == 2
    )

    refused = client.delete(f"/api/v1/credential-stores/{cid}", headers=_headers(client))
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "credential_store_has_links"
    assert refused.json()["error"]["details"] == {"link_count": 2}

    removed = client.delete(
        f"/api/v1/credential-stores/{cid}?remove_links=true", headers=_headers(client)
    )
    assert removed.status_code == 200
    remaining = {
        c["credential_id"]
        for c in client.get("/api/v1/credentials", headers=_headers(client)).json()
    }
    assert remaining == {"vault"}


def test_validation_errors_never_echo_the_submitted_secrets(client: TestClient) -> None:
    # Valid account values, but the required "label" is missing: FastAPI's default 422 repeats
    # the whole submitted body as `input`.
    missing_label = client.post(
        "/api/v1/credentials",
        headers=_headers(client),
        json={"credential_id": "vault", "kind": "bitwarden_account", "payload": dict(ACCOUNT)},
    )
    assert missing_label.status_code == 422
    assert [error["loc"] for error in missing_label.json()["error"]["details"]["errors"]] == [
        ["body", "label"]
    ]

    # The connection body has no secret field, but a client may send one: unknown keys are
    # echoed by the default handler too.
    missing_name = client.post(
        "/api/v1/credential-stores",
        headers=_headers(client),
        json={"credential_id": "vault", "server": "bitwarden_eu", **ACCOUNT},
    )
    assert missing_name.status_code == 422

    for response in (missing_label, missing_name):
        for value in ACCOUNT.values():
            assert value not in response.text
        for name in ("master_password", "client_secret"):
            assert name not in response.text


# -- servers and connection test ---------------------------------------------------------------


def _fake_vault(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Point the application's vault runtime at the in-memory fake server."""

    import httpx

    from tests.unit.vaultwarden_fake import FakeServer

    server = FakeServer()
    server.add(server.item_key_cipher(login={"password": "route-test-password"}))
    manager = client.app.state.vault_connections  # type: ignore[attr-defined]
    monkeypatch.setattr(
        manager,
        "_http_client_factory",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(server.handler)),
    )
    return server


def _vault_account(client: TestClient, credential_id: str = "fake", email: str = ALICE) -> None:
    from tests.unit.vaultwarden_fake import ACCOUNT_PAYLOAD

    created = client.post(
        "/api/v1/credentials",
        headers=_headers(client, email),
        json={
            "credential_id": credential_id,
            "kind": "bitwarden_account",
            "label": "Fake",
            "payload": dict(ACCOUNT_PAYLOAD),
        },
    )
    assert created.status_code == 200, created.text


def test_the_server_catalog_is_one_source_for_the_ui(client: TestClient) -> None:
    response = client.get("/api/v1/credential-stores/servers", headers=_headers(client))

    assert response.status_code == 200
    assert response.json() == [
        {
            "id": "bitwarden_us",
            "label": "Bitwarden (US cloud)",
            "verified": False,
            "requires_base_url": False,
        },
        {
            "id": "bitwarden_eu",
            "label": "Bitwarden (EU cloud)",
            "verified": False,
            "requires_base_url": False,
        },
        {
            "id": "custom",
            "label": "Vaultwarden / self-hosted",
            "verified": True,
            "requires_base_url": True,
        },
    ]
    assert client.get("/api/v1/credential-stores/servers").status_code in (401, 403)


def test_a_saved_connection_test_reports_counts_and_the_replica_state(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _fake_vault(client, monkeypatch)
    _vault_account(client)
    created = _create(
        client, credential_id="fake", server="custom", base_url="https://vault.example.org"
    )
    cid = created.json()["connection_id"]

    tested = client.post(f"/api/v1/credential-stores/{cid}/test", headers=_headers(client))

    assert tested.status_code == 200, tested.text
    assert tested.json() == {"ok": True, "item_count": 1, "collection_count": 1, "error_code": None}
    assert "route-test-password" not in tested.text
    listed = client.get("/api/v1/credential-stores", headers=_headers(client)).json()[0]
    assert listed["last_ok_at"] is not None and listed["last_error_code"] is None
    assert listed["replica_state"] == "idle"  # a test uses a temporary client

    server.token_status = 400
    failed = client.post(f"/api/v1/credential-stores/{cid}/test", headers=_headers(client))
    assert failed.json() == {
        "ok": False,
        "item_count": None,
        "collection_count": None,
        "error_code": "auth_failed",
    }


def test_a_draft_test_is_validated_like_a_create_and_persists_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_vault(client, monkeypatch)
    _vault_account(client)
    url = "/api/v1/credential-stores/test"

    ok = client.post(
        url,
        headers=_headers(client),
        json={"server": "custom", "base_url": "https://vault.example.org", "credential_id": "fake"},
    )
    assert ok.json()["ok"] is True and ok.json()["item_count"] == 1

    # Invalid drafts count against the same per-user budget of five.
    for body in (
        {"server": "custom", "base_url": "http://vault.example.org", "credential_id": "fake"},
        {"server": "custom", "credential_id": "fake"},
        {"server": "nowhere", "credential_id": "fake"},
        {"server": "bitwarden_eu", "credential_id": "no-such-credential"},
    ):
        response = client.post(url, headers=_headers(client), json=body)
        assert response.status_code == 400, body
    assert client.get("/api/v1/credential-stores", headers=_headers(client)).json() == []


def test_a_test_only_reaches_your_own_connection_and_credential(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _fake_vault(client, monkeypatch)
    _vault_account(client)
    cid = _create(
        client, credential_id="fake", server="custom", base_url="https://vault.example.org"
    ).json()["connection_id"]

    foreign = client.post(f"/api/v1/credential-stores/{cid}/test", headers=_headers(client, BOB))
    draft = client.post(
        "/api/v1/credential-stores/test",
        headers=_headers(client, BOB),
        json={"server": "custom", "base_url": "https://vault.example.org", "credential_id": "fake"},
    )

    assert foreign.status_code == 404
    assert draft.status_code == 400  # the credential is not Bob's
    assert server.token_calls == 0


def test_tests_are_limited_per_user(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    server = _fake_vault(client, monkeypatch)
    _vault_account(client)
    _vault_account(client, "fake-bob", BOB)
    body = {"server": "custom", "base_url": "https://vault.example.org", "credential_id": "fake"}

    statuses = [
        client.post("/api/v1/credential-stores/test", headers=_headers(client), json=body)
        for _ in range(6)
    ]

    assert [r.status_code for r in statuses] == [200] * 5 + [429]
    assert statuses[-1].json()["error"]["code"] == "rate_limited"
    assert server.token_calls == 5
    # Another user has their own budget.
    other = client.post(
        "/api/v1/credential-stores/test",
        headers=_headers(client, BOB),
        json={**body, "credential_id": "fake-bob"},
    )
    assert other.status_code == 200


def test_the_replica_state_is_shown_only_for_a_client_built_from_the_returned_row(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_vault(client, monkeypatch)
    _vault_account(client)
    cid = _create(
        client, credential_id="fake", server="custom", base_url="https://vault.example.org"
    ).json()["connection_id"]
    manager = client.app.state.vault_connections  # type: ignore[attr-defined]

    async def use() -> None:
        await manager.acquire(cid, user_email=ALICE)

    client.portal.call(use)  # type: ignore[union-attr]
    url = f"/api/v1/credential-stores/{cid}"
    assert client.get(url, headers=_headers(client)).json()["replica_state"] == "ready"

    # A change leaves this replica's client built from an older revision: not reported.
    renamed = client.patch(url, headers=_headers(client), json={"name": "Renamed"})
    assert renamed.json()["replica_state"] == "idle"
    assert client.get(url, headers=_headers(client)).json()["replica_state"] == "idle"

    client.portal.call(use)  # type: ignore[union-attr]  # rebuilt from the new revision
    assert client.get(url, headers=_headers(client)).json()["replica_state"] == "ready"

    # A new version of the account credential does the same.
    _vault_account(client, "fake")
    assert client.get(url, headers=_headers(client)).json()["replica_state"] == "idle"


def test_operators_over_rest(client: TestClient) -> None:
    assert _account(client).status_code == 200
    created = _create(client, operators=[{"agent_id": "agent-1", "mode": "read"}])
    assert created.status_code == 200, created.text
    assert created.json()["operators"] == [{"agent_id": "agent-1", "mode": "read"}]
    cid = created.json()["connection_id"]
    url = f"/api/v1/credential-stores/{cid}/operators"

    assert client.get(url, headers=_headers(client)).json() == [
        {"agent_id": "agent-1", "mode": "read"}
    ]
    removed = client.delete(f"{url}/agent-1", headers=_headers(client))
    assert (removed.status_code, removed.json()) == (200, [])
    again = client.delete(f"{url}/agent-1", headers=_headers(client))
    assert (again.status_code, again.json()["error"]["code"]) == (404, "not_found")
    put = client.put(f"{url}/agent-1", headers=_headers(client), json={"mode": "read"})
    assert (put.status_code, put.json()) == (200, [{"agent_id": "agent-1", "mode": "read"}])
    connection = client.get(f"/api/v1/credential-stores/{cid}", headers=_headers(client)).json()
    assert connection["operators"] == [{"agent_id": "agent-1", "mode": "read"}]


def test_operator_refusals_are_typed_and_scoped_to_the_owner(client: TestClient) -> None:
    assert _account(client).status_code == 200
    cid = _create(client).json()["connection_id"]
    url = f"/api/v1/credential-stores/{cid}/operators"

    unsupported = client.put(
        f"{url}/agent-1", headers=_headers(client), json={"mode": "read_write"}
    )
    assert (unsupported.status_code, unsupported.json()["error"]["code"]) == (
        400,
        "credential_store_mode_not_supported",
    )
    foreign = client.put(f"{url}/agent-bob", headers=_headers(client), json={"mode": "read"})
    assert (foreign.status_code, foreign.json()["error"]["code"]) == (
        400,
        "credential_store_operator_not_allowed",
    )
    refused_create = _create(
        client, name="Other", operators=[{"agent_id": "agent-bob", "mode": "read"}]
    )
    assert refused_create.json()["error"]["code"] == "credential_store_operator_not_allowed"
    assert [
        c["name"] for c in client.get("/api/v1/credential-stores", headers=_headers(client)).json()
    ] == ["Home"]

    # Bob can neither read nor change Alice's connection operators.
    for response in (
        client.get(url, headers=_headers(client, BOB)),
        client.put(f"{url}/agent-bob", headers=_headers(client, BOB), json={"mode": "read"}),
        client.delete(f"{url}/agent-1", headers=_headers(client, BOB)),
    ):
        assert (response.status_code, response.json()["error"]["code"]) == (404, "not_found")
    assert client.get(url, headers=_headers(client)).json() == []
