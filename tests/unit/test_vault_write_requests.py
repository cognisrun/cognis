"""``request_credential`` whose value goes to the user's vault, from the call to the stored item."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, update

from cognis.core import notification_resolution
from cognis.core.credential_vault_request import plan_vault_request
from cognis.login_binding import UnreadableSiteError
from cognis.models.credential import CredentialAccessError
from cognis.providers.credentials import vaultwarden
from cognis.providers.credentials.encrypted_db import EncryptedDBCredentialsProvider
from cognis.providers.credentials.external import VaultwardenCredentialSource
from cognis.providers.credentials.vaultwarden_connection import VaultwardenConnections
from cognis.store.models import CredentialRow, CredentialStoreConnectionRow, NotificationRow
from tests.unit.store_connections import add_store_connection
from tests.unit.test_linked_credentials import (  # noqa: F401
    OWNER,
    SECRET,
    _agent,
    _approve,
    _Env,
    _link,
    _row,
    backend,
    env,
)
from tests.unit.test_vault_credential_tools_loop import (
    _hard_profile,
    _run,
    _store,
    _stored_grants,
    _tool_message,
    _ToolCallsLLM,
)
from tests.unit.vaultwarden_fake import ACCOUNT_PAYLOAD, COLLECTION_ID, enc_string

pytestmark = pytest.mark.asyncio

BOTH = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
TYPED = "typed-by-the-person-6d20"
CREATE = {
    "credential_id": "weather",
    "kind": "username_password",
    "label": "Weather",
    "metadata": {"domain": "weather.example.com"},
    "store": "vault",
}
LOGIN = {"response_payload": {"username": "alice", "password": TYPED}}


async def _configure(vault: _Env, **values: Any) -> None:
    """The owner changes the settings of the connection."""

    async with vault.session_factory() as session:
        await session.execute(
            update(CredentialStoreConnectionRow)
            .where(CredentialStoreConnectionRow.connection_id == "home")
            .values(**values)
        )
        await session.commit()


@pytest_asyncio.fixture
async def vault(
    env: _Env,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> _Env:
    """A vault its owner opened for changes."""

    monkeypatch.setattr(vaultwarden, "_WRITE_CHECK_DELAYS", (0.0, 0.0))
    await _configure(env, read_only=False, new_items_collection_id=COLLECTION_ID)
    return env


@pytest_asyncio.fixture
async def replica(vault: _Env) -> AsyncIterator[EncryptedDBCredentialsProvider]:
    """Another controller on the same database and the same vault, with its own copy of it."""

    provider = EncryptedDBCredentialsProvider(vault.session_factory, vault.key_path)
    connections = VaultwardenConnections(
        session_factory=vault.session_factory,
        read_account=provider.read_owner_credential,
        replica_id="another-replica",
        clock=lambda: vault.clock[0],
        sleep=lambda _: asyncio.sleep(3600),
        http_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(vault.server.handler)
        ),
        flush_delay=0.0,
    )
    provider.register_external_source("vaultwarden", VaultwardenCredentialSource(connections))
    yield provider
    await connections.aclose()


async def _value(provider: Any, ref: str) -> Any:
    credential_id = ref.split(".", 1)[0]
    resolved = await provider.resolve_ref(
        f"$credential:{ref}", agent=_agent(credential_id), user_email=OWNER
    )
    return resolved.value


async def _sites(vault: _Env, credential_id: str) -> list[dict[str, str]]:
    """Where a browser may enter the values of a credential."""

    record = await vault.provider.get_credential(credential_id, OWNER)
    return list(await vault.provider.site_bindings(record))


async def _everything_stored(vault: _Env) -> str:
    async with vault.session_factory() as session:
        notifications = (await session.execute(select(NotificationRow))).scalars().all()
        credentials = (await session.execute(select(CredentialRow))).scalars().all()
    return str([(row.payload, row.resolution) for row in notifications]) + str(
        [(row.label, row.description, row.metadata_json, row.external_ref) for row in credentials]
    )


def _result(llm: _ToolCallsLLM) -> dict[str, Any]:
    content = _tool_message(llm)
    assert 'trust="untrusted"' in content  # a label can come from the vault
    return dict(json.loads(content[content.index("{") : content.rindex("}") + 1]))


async def _request(vault: _Env, notification_id: str, **arguments: Any) -> SimpleNamespace:
    """A request the agent made, as it waits for its answer."""

    payload = await plan_vault_request(
        vault.provider,
        user_email=OWNER,
        arguments=arguments,
        store=arguments.get("store"),
    )
    assert payload is not None
    return SimpleNamespace(
        notification_id=notification_id,
        payload={
            "credential_id": arguments["credential_id"],
            "origin_agent_id": "agent-1",
            **payload,
        },
    )


@BOTH
@pytest.mark.parametrize(
    ("kind", "answer", "field", "item_type"),
    [
        ("username_password", LOGIN, "password", "login"),
        ("username_password", {"response": f"alice\n{TYPED}"}, "password", "login"),
        ("token", {"response_payload": {"token": TYPED}}, "password", "login"),
        ("text", {"response": TYPED}, "notes", "secure_note"),
    ],
)
async def test_a_new_value_becomes_a_vault_item_and_never_reaches_the_model(
    vault: _Env, kind: str, answer: dict[str, Any], field: str, item_type: str
) -> None:
    metadata = CREATE["metadata"] if item_type == "login" else {}
    llm = _ToolCallsLLM(("request_credential", {**CREATE, "kind": kind, "metadata": metadata}))

    _, notifications, agent = await _run(vault, llm, answer=answer)

    # The form says where the value goes.
    asked = notifications.created[0]["payload"]
    assert asked["vault"]["action"] == "create"
    assert (asked["vault"]["store_name"], asked["vault"]["collection_name"]) == ("home", "Team")
    # The agent learns how to use it, and may.
    result = _result(llm)
    assert result["credential_id"] == "weather"
    assert result["vault_item"] == "created"
    assert result["credential_usable_by_agent"] is True
    assert field in result["credential_fields"]
    assert await _stored_grants(vault) == ["weather"]
    assert await _value(vault.provider, f"weather.{field}") == TYPED
    # The vault has one new item; Cognis keeps the link alone.
    item = await vault.provider.describe_external_item(
        OWNER, {"connection_id": "home", "item_id": vault.server.ciphers[-1]["id"]}
    )
    assert (item.name, item.item_type, item.collection_ids) == (
        "Weather",
        item_type,
        (COLLECTION_ID,),
    )
    row = await _row(vault, "weather")
    assert row.source == "vaultwarden"
    assert row.external_ref == {"connection_id": "home", "item_id": item.item_id}
    if item_type == "login":
        assert row.metadata_json["domain"] == "weather.example.com"
    assert TYPED not in str(llm.calls) + str(notifications.created)
    assert TYPED not in await _everything_stored(vault)


async def test_one_site_can_be_named_in_several_ways(vault: _Env) -> None:
    metadata = {
        "domain": "weather.example.com",
        "origin": "https://weather.example.com",
        "login_url": "https://weather.example.com:443/login",
    }
    llm = _ToolCallsLLM(("request_credential", {**CREATE, "metadata": metadata}))

    _, notifications, _ = await _run(vault, llm, answer=LOGIN)

    asked = notifications.created[0]["payload"]["vault"]
    assert asked["website"] == "https://weather.example.com"
    assert (await _row(vault, "weather")).metadata_json["domain"] == "weather.example.com"


ONLY = "In the browser, Cognis enters it only on "


@pytest.mark.parametrize(
    ("metadata", "website", "shown", "sites"),
    [
        (
            {"domain": "www.example.com"},
            "https://www.example.com",
            f"{ONLY}example.com.",
            [{"domain": "example.com"}, {"origin": "https://www.example.com"}],
        ),
        (
            {"origin": "http://192.0.2.7:8080"},
            "http://192.0.2.7:8080",
            f"{ONLY}192.0.2.7, http://192.0.2.7:8080.",
            [{"domain": "192.0.2.7"}, {"origin": "http://192.0.2.7:8080"}],
        ),
        (
            {"origin": "http://localhost:8080"},
            "http://localhost:8080",
            f"{ONLY}http://localhost:8080.",
            [{"origin": "http://localhost:8080"}],
        ),
        (
            {"login_url": "https://shop.example.com:8443/login?next=/"},
            "https://shop.example.com:8443",
            f"{ONLY}shop.example.com.",
            [{"domain": "shop.example.com"}, {"origin": "https://shop.example.com:8443"}],
        ),
        # What the person reads is where the value goes, not what the address looks like.
        (
            {"origin": "https://bank.example.com@shop.example.net"},
            "https://shop.example.net",
            f"{ONLY}shop.example.net.",
            [{"domain": "shop.example.net"}, {"origin": "https://shop.example.net"}],
        ),
        ({}, None, "It names no website, so the browser can enter it on any page.", []),
    ],
)
async def test_a_new_item_belongs_to_the_site_the_form_showed(
    vault: _Env,
    metadata: dict[str, Any],
    website: str | None,
    shown: str,
    sites: list[dict[str, str]],
) -> None:
    arguments = {**CREATE, "metadata": metadata, "description": "Any page is fine."}
    request = await _request(vault, "r1", **arguments)

    await _approve(vault, request, **LOGIN)

    assert request.payload["vault"]["browser_use"] == shown
    # Channels show only the message; the agent's words do not replace the line of Cognis.
    assert request.payload["message"] == f"Any page is fine.\n\n{shown}"
    assert await _sites(vault, "weather") == sites
    stored = await vault.provider.describe_external_item(
        OWNER, (await _row(vault, "weather")).external_ref
    )
    assert stored.websites == ((website,) if website else ())


async def test_a_new_value_goes_to_every_site_of_its_item_and_no_other(vault: _Env) -> None:
    item_id = vault.server.add(
        vault.server.item_key_cipher(
            name="Shop",
            login={"password": "old", "uris": ["https://a.example.com", "https://b.example.net"]},
        )
    )
    vault.clock[0] += 31
    ref = {"connection_id": "home", "item_id": item_id}
    await _link(vault, "shop", external_ref=ref)
    before = await _sites(vault, "shop")
    # The site an agent names is only a check, it adds nothing to the item.
    request = await _request(
        vault, "r1", credential_id="shop", metadata={"origin": "https://b.example.net"}
    )

    await _approve(vault, request, response_payload={"password": TYPED})

    assert [site["domain"] for site in before if "domain" in site] == [
        "a.example.com",
        "b.example.net",
    ]
    assert request.payload["vault"]["browser_use"] == f"{ONLY}a.example.com, b.example.net."
    assert await _sites(vault, "shop") == before
    assert await _value(vault.provider, "shop.password") == TYPED


async def test_the_form_promises_no_site_the_item_does_not_name(vault: _Env) -> None:
    """One credential remembers a site the item had once, another one of the item never knew it."""

    await _link(vault, metadata={"domain": "mail.example.org"})
    await _link(vault, "mail-again", metadata=None)
    vault.server.change(
        vault.item_id, login={**vault.server.cipher(vault.item_id)["login"], "uris": []}
    )
    vault.clock[0] += 31

    request = await _request(vault, "r1", **MAIL)

    assert await _sites(vault, "mail") == [{"domain": "mail.example.org"}]
    assert await _sites(vault, "mail-again") == []
    assert "on any page" in request.payload["vault"]["browser_use"]


async def test_an_item_with_an_unreadable_site_gets_a_value_no_page_receives(vault: _Env) -> None:
    item_id = vault.server.add(
        vault.server.item_key_cipher(
            name="Broken", login={"password": "old", "uris": ["https://[broken"]}
        )
    )
    vault.clock[0] += 31
    ref = {"connection_id": "home", "item_id": item_id}
    await _link(vault, "broken", external_ref=ref)
    request = await _request(vault, "r1", credential_id="broken")

    await _approve(vault, request, response_payload={"password": TYPED})

    assert "on no page" in request.payload["vault"]["browser_use"]
    with pytest.raises(UnreadableSiteError):
        await _sites(vault, "broken")


@BOTH
async def test_a_new_value_of_a_linked_credential_goes_into_its_item(vault: _Env) -> None:
    await _link(vault)
    llm = _ToolCallsLLM(
        ("request_credential", {"credential_id": "mail", "kind": "token", "label": "New password"})
    )

    _, notifications, _ = await _run(
        vault, llm, allowed=("mail",), answer={"response_payload": {"password": TYPED}}
    )

    asked = notifications.created[0]["payload"]
    assert (asked["label"], asked["required_fields"]) == ("Mail", ["password"])
    assert (asked["vault"]["action"], asked["vault"]["item_name"]) == ("update", "Mail")
    result = _result(llm)
    assert (result["vault_item"], result["credential_fields"]) == ("updated", ["password"])
    assert await _value(vault.provider, "mail.password") == TYPED
    assert await _value(vault.provider, "mail.username") == "alice"
    assert await _value(vault.provider, "mail.fields.api key") == "custom-field-value"
    assert len(vault.server.ciphers) == 1
    assert (await _row(vault)).version == 2
    assert TYPED not in str(llm.calls) + str(notifications.created)
    assert TYPED not in await _everything_stored(vault)


async def test_a_request_can_name_the_fields_to_change(vault: _Env) -> None:
    await _link(vault)
    request = await _request(
        vault, "r1", credential_id="mail", required_fields=["username", "fields.api key"]
    )

    await _approve(vault, request, response_payload={"username": "alice2", "fields.api key": TYPED})

    assert await _value(vault.provider, "mail.username") == "alice2"
    assert await _value(vault.provider, "mail.fields.api key") == TYPED
    assert await _value(vault.provider, "mail.password") == SECRET


@BOTH
async def test_a_new_value_brings_a_revoked_link_back(vault: _Env) -> None:
    await _link(vault)
    await vault.provider.revoke_credential("mail", OWNER)
    request = await _request(vault, "r1", credential_id="mail")

    await _approve(vault, request, response_payload={"password": TYPED})

    assert (await _row(vault)).status == "active"
    assert await _value(vault.provider, "mail.password") == TYPED


@BOTH
async def test_every_replica_serves_the_new_value_at_once(
    vault: _Env, replica: EncryptedDBCredentialsProvider
) -> None:
    await _link(vault)
    # The other replica looked at the vault a moment ago and would not look again for a while.
    assert await _value(replica, "mail.password") == SECRET
    request = await _request(vault, "r1", credential_id="mail")

    await _approve(vault, request, response_payload={"password": TYPED})

    assert await _value(replica, "mail.password") == TYPED


@BOTH
async def test_no_replica_serves_a_value_it_knows_to_be_replaced(
    vault: _Env, replica: EncryptedDBCredentialsProvider
) -> None:
    await _link(vault)
    await _link(vault, "mail-again")  # another credential of the same item
    other = vault.server.add(
        vault.server.item_key_cipher(name="Other", login={"password": "other-pw"})
    )
    vault.clock[0] += 31
    await _link(
        vault, "other", label="Other", external_ref={"connection_id": "home", "item_id": other}
    )
    request = await _request(vault, "r1", credential_id="mail")
    write = vault.source.update_item

    async def after_the_replica_looked(*args: Any, **kwargs: Any) -> Any:
        # The replica confirms the old value at the last moment before the write.
        vault.clock[0] += 31
        assert await _value(replica, "mail.password") == SECRET
        return await write(*args, **kwargs)

    vault.source.update_item = after_the_replica_looked
    await _approve(vault, request, response_payload={"password": TYPED})
    vault.server.online = False

    for ref in ("mail.password", "mail-again.password"):
        # The replica that wrote it has the new value; the other one says it cannot check.
        assert await _value(vault.provider, ref) == TYPED
        with pytest.raises(CredentialAccessError) as refused:
            await _value(replica, ref)
        assert refused.value.code == "credential_source_stale"
    # Everything else keeps working through the outage.
    assert await _value(replica, "other.password") == "other-pw"

    vault.server.online = True
    vault.clock[0] += 31
    assert await _value(replica, "mail.password") == TYPED


@BOTH
async def test_another_connection_to_the_same_vault_serves_the_new_value_at_once(
    vault: _Env,
) -> None:
    await add_store_connection(vault.provider, vault.session_factory, OWNER, "second")
    await _link(vault)
    ref = {"connection_id": "second", "item_id": vault.item_id}
    await _link(vault, "mail-again", external_ref=ref)
    request = await _request(vault, "r1", **MAIL)
    assert await _value(vault.provider, "mail-again.password") == SECRET

    await _approve(vault, request, response_payload={"password": TYPED})

    assert await _value(vault.provider, "mail-again.password") == TYPED


async def test_a_write_recorded_late_does_not_hide_a_newer_one(
    vault: _Env, replica: EncryptedDBCredentialsProvider
) -> None:
    await _link(vault)
    renew = vault.provider.renew_linked_credential_in
    recorded: list[dict[str, Any]] = []

    async def record(*args: Any, **kwargs: Any) -> Any:
        recorded.append(kwargs)
        return await renew(*args, **kwargs)

    vault.provider.renew_linked_credential_in = record  # type: ignore[method-assign]
    first = await _request(vault, "r1", **MAIL)
    await _approve(vault, first, response_payload={"password": "first-value"})
    assert await _value(replica, "mail.password") == "first-value"
    second = await _request(vault, "r2", **MAIL)
    await _approve(vault, second, response_payload={"password": TYPED})
    # The transaction of the first answer ends only now.
    async with vault.session_factory() as session, session.begin():
        ref = {"connection_id": "home", "item_id": vault.item_id}
        await renew(session, "mail", OWNER, ref, **recorded[0])
    vault.server.online = False

    with pytest.raises(CredentialAccessError) as refused:
        await _value(replica, "mail.password")
    assert refused.value.code == "credential_source_stale"


async def _account(vault: _Env, credential_id: str) -> None:
    await vault.provider.upsert_credential(
        credential_id=credential_id,
        user_email=OWNER,
        kind="bitwarden_account",
        label="Another account",
        payload=dict(ACCOUNT_PAYLOAD),
        user_managed=True,
    )


@pytest.mark.parametrize("switched", ["details", "recreated", "server"])
@pytest.mark.parametrize("action", ["create", "update"])
async def test_a_connection_switched_to_another_vault_does_not_get_the_value(
    vault: _Env, action: str, switched: str
) -> None:
    """The person typed it into a form that named the vault as it was then."""

    await _link(vault)
    request = await _request(vault, "r1", **(CREATE if action == "create" else MAIL))
    if switched == "details":
        await _account(vault, "account-home")
    elif switched == "recreated":
        # The same ID and version as before, for another account.
        await _account(vault, "account-spare")
        await _configure(vault, credential_id="account-spare", revision=2)
        await vault.provider.delete_credential("account-home", OWNER)
        await _account(vault, "account-home")
        await _configure(vault, credential_id="account-home", revision=3)
    else:
        # A restored copy: the same items with the same IDs and revisions.
        await _configure(vault, base_url="https://copy.example.org", revision=2)

    with pytest.raises(ValueError, match="another server or account"):
        await _approve(vault, request, **LOGIN)

    assert vault.server.writes == []
    assert (await vault.service.get("r1")).status == "pending"


@BOTH
@pytest.mark.parametrize("action", ["create", "update"])
async def test_a_connection_switched_during_the_write_gets_no_working_link(
    vault: _Env, action: str
) -> None:
    await _link(vault)
    request = await _request(vault, "r1", **(CREATE if action == "create" else MAIL))
    write = getattr(vault.source, f"{action}_item")

    async def then_the_owner_switches(*args: Any, **kwargs: Any) -> Any:
        written = await write(*args, **kwargs)
        await _configure(vault, base_url="https://copy.example.org", revision=2)
        return written

    setattr(vault.source, f"{action}_item", then_the_owner_switches)
    # It says what the vault holds now, and claims no credential.
    with pytest.raises(ValueError, match="The vault has the new value, but its connection"):
        await _approve(vault, request, **LOGIN)

    assert len(vault.server.writes) == 1
    assert not await vault.provider.credential_exists("weather", OWNER)
    assert (await _row(vault)).version == 1
    assert await _stored_grants(vault) == []


async def test_a_renamed_connection_is_the_same_vault(vault: _Env) -> None:
    request = await _request(vault, "r1", **CREATE)
    await _configure(vault, name="Renamed", revision=2)

    await _approve(vault, request, **LOGIN)

    assert await _value(vault.provider, "weather.password") == TYPED


REFUSED_CREATIONS: list[tuple[dict[str, Any], dict[str, Any], str]] = [
    ({"read_only": True}, {}, "vault_read_only"),
    ({"new_items_collection_id": "gone"}, {}, "vault_write_refused"),
    ({}, {"kind": "totp_seed"}, "vault_kind_not_supported"),
    ({}, {"label": "mail"}, "similar_vault_item_exists"),
    ({}, {"store": "elsewhere"}, "store_not_found"),
    ({}, {"credential_id": "kept"}, "credential_already_exists"),
    ({}, {"credential_id": "weather.main"}, "schema_violation"),
    ({}, {"label": "  "}, "schema_violation"),
    ({}, {"scope": "agent"}, "schema_violation"),
    ({}, {"agent_id": "agent-1"}, "schema_violation"),
    ({}, {"metadata": {"note": "x"}}, "schema_violation"),
    (
        {},
        {"metadata": {"domain": "example.com", "login_url": "https://login.example.com"}},
        "vault_website_invalid",
    ),
    ({}, {"metadata": {"origin": "https://[x"}}, "vault_website_invalid"),
    ({}, {"metadata": {"origin": "ftp://example.com"}}, "vault_website_invalid"),
    ({}, {"metadata": {"origin": "ftp://example.com:21"}}, "vault_website_invalid"),
    ({}, {"metadata": {"origin": "https://example.com:port"}}, "vault_website_invalid"),
    ({}, {"metadata": {"origin": "https://example.com:0"}}, "vault_website_invalid"),
    ({}, {"metadata": {"origin": "example.com"}}, "vault_website_invalid"),
    ({}, {"metadata": {"domain": "not a host"}}, "vault_website_invalid"),
    ({}, {"metadata": {"domain": "localhost:8080"}}, "vault_website_invalid"),
    ({}, {"metadata": {"origin": "https:/example.com"}}, "vault_website_invalid"),
    ({}, {"metadata": {"domain": "example.com", "login_url": 123}}, "vault_website_invalid"),
    # A note keeps no website, and its value would go to any page.
    ({}, {"kind": "text"}, "vault_website_invalid"),
    ({}, {"link": {"connection_id": "home", "item_id": "x"}}, "schema_violation"),
    ({"enabled": False}, {}, "store_not_found"),
]


@pytest.mark.parametrize(("settings", "arguments", "code"), REFUSED_CREATIONS)
async def test_a_refused_creation_asks_nobody(
    vault: _Env, settings: dict[str, Any], arguments: dict[str, Any], code: str
) -> None:
    await _configure(vault, **settings) if settings else None
    await _store(vault, "kept")
    llm = _ToolCallsLLM(("request_credential", {**CREATE, **arguments}))

    _, notifications, _ = await _run(vault, llm, allowed=("kept",), answer=LOGIN)

    assert code in _tool_message(llm)
    assert notifications.created == []
    assert vault.server.writes == []


@pytest.mark.parametrize(
    ("settings", "arguments", "code"),
    [
        ({"read_only": True}, {}, "vault_read_only"),
        ({}, {"required_fields": ["otp"]}, "vault_item_field_missing"),
        ({}, {"required_fields": ["fields.none"]}, "vault_item_field_missing"),
        ({}, {"metadata": {"domain": "other.example.net"}}, "vault_item_website_differs"),
        (
            {},
            {"metadata": {"origin": "https://mail.example.org", "domain": "other.example.net"}},
            "vault_item_website_differs",
        ),
        ({}, {"store": "elsewhere"}, "store_not_found"),
    ],
)
async def test_a_refused_change_asks_nobody(
    vault: _Env, settings: dict[str, Any], arguments: dict[str, Any], code: str
) -> None:
    await _link(vault)
    await _configure(vault, **settings) if settings else None
    llm = _ToolCallsLLM(
        (
            "request_credential",
            {"credential_id": "mail", "kind": "token", "label": "L", **arguments},
        )
    )

    _, notifications, _ = await _run(vault, llm, allowed=("mail",), answer=LOGIN)

    assert code in _tool_message(llm)
    assert notifications.created == []
    assert vault.server.writes == []


async def test_an_account_without_the_right_asks_nobody_for_a_new_item(vault: _Env) -> None:
    vault.server.collections[0]["readOnly"] = True
    vault.server.revision += 1
    llm = _ToolCallsLLM(("request_credential", CREATE))

    _, notifications, _ = await _run(vault, llm, answer=LOGIN)

    assert "vault_write_refused" in _tool_message(llm)
    assert notifications.created == []


async def test_an_account_without_the_right_changes_no_item(vault: _Env) -> None:
    await _link(vault)
    vault.server.cipher(vault.item_id)["edit"] = False
    vault.server.revision += 1
    request = await _request(vault, "r1", credential_id="mail")

    with pytest.raises(ValueError, match="refused"):
        await _approve(vault, request, response_payload={"password": TYPED})

    assert vault.server.writes == []
    assert (await _row(vault)).version == 1


@pytest.mark.parametrize(
    "arguments",
    [
        CREATE,
        {"credential_id": "mail", "kind": "token", "label": "Mail"},
        {"credential_id": "mail", "kind": "token", "label": "Mail", "store": "credentials"},
    ],
)
async def test_a_hard_profile_keeps_a_request_to_the_built_in_store(
    vault: _Env, arguments: dict[str, Any]
) -> None:
    await _link(vault)
    llm = _ToolCallsLLM(("request_credential", arguments))

    _, notifications, _ = await _run(
        vault,
        llm,
        allowed=("mail",),
        tool_profile=_hard_profile("request_credential"),
        answer=LOGIN,
    )

    assert "store_not_in_profile" in _tool_message(llm)
    assert notifications.created == []


@BOTH
async def test_an_item_changed_since_the_request_is_not_overwritten(vault: _Env) -> None:
    await _link(vault)
    request = await _request(vault, "r1", credential_id="mail")
    login = {**vault.server.cipher(vault.item_id)["login"]}
    vault.server.change(vault.item_id, login=login)

    for _ in range(2):  # the form stays open, and sending it again changes nothing
        with pytest.raises(ValueError, match="changed in the vault"):
            await _approve(vault, request, response_payload={"password": TYPED})

    assert vault.server.writes == []
    assert (await vault.service.get("r1")).status == "pending"
    # A new request starts from what the vault holds now.
    again = await _request(vault, "r2", credential_id="mail")
    await _approve(vault, again, response_payload={"password": TYPED})
    assert await _value(vault.provider, "mail.password") == TYPED


@BOTH
async def test_a_connection_closed_for_changes_meanwhile_is_not_written(vault: _Env) -> None:
    await _link(vault)
    change = await _request(vault, "r1", credential_id="mail")
    create = await _request(vault, "r2", **CREATE)
    await _configure(vault, read_only=True)

    with pytest.raises(ValueError, match="read-only"):
        await _approve(vault, change, response_payload={"password": TYPED})
    with pytest.raises(ValueError, match="read-only"):
        await _approve(vault, create, **LOGIN)

    assert vault.server.writes == []


@BOTH
@pytest.mark.parametrize("action", ["create", "update"])
async def test_a_vault_lost_during_the_write_leaves_a_form_that_can_be_sent_again(
    vault: _Env, action: str
) -> None:
    await _link(vault)
    request = await _request(vault, "r1", **(CREATE if action == "create" else MAIL))
    vault.server.write_queue = ["offline"]

    with pytest.raises(ValueError, match="may or may not have been saved"):
        await _approve(vault, request, **LOGIN)
    with pytest.raises(ValueError, match="nothing was saved"):
        await _approve(vault, request, **LOGIN)
    assert not await vault.provider.credential_exists("weather", OWNER)
    assert await _stored_grants(vault) == []

    vault.server.online = True
    await _approve(vault, request, **LOGIN)

    credential_id = "weather" if action == "create" else "mail"
    assert await _value(vault.provider, f"{credential_id}.password") == TYPED
    assert len(vault.server.ciphers) == (2 if action == "create" else 1)
    assert await _stored_grants(vault) == [credential_id]


MAIL = {"credential_id": "mail"}


@BOTH
@pytest.mark.parametrize("action", ["create", "update"])
async def test_a_database_failure_after_the_vault_write_is_repaired_by_sending_again(
    vault: _Env, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    await _link(vault)
    request = await _request(vault, "r1", **(CREATE if action == "create" else MAIL))
    method = "link_prepared_credential" if action == "create" else "renew_linked_credential_in"

    async def fails(*_: Any, **__: Any) -> None:
        raise ConnectionError("database is gone")

    with monkeypatch.context() as patch:
        patch.setattr(vault.provider, method, fails)
        with pytest.raises(ConnectionError):
            await _approve(vault, request, **LOGIN)
    assert len(vault.server.writes) == 1

    await _approve(vault, request, **LOGIN)

    # The second answer found what the first one wrote.
    assert len(vault.server.writes) == 1
    assert len(vault.server.ciphers) == (2 if action == "create" else 1)
    credential_id = "weather" if action == "create" else "mail"
    assert await _value(vault.provider, f"{credential_id}.password") == TYPED


async def test_an_item_edited_after_a_lost_creation_is_named_instead_of_repeated(
    vault: _Env,
) -> None:
    request = await _request(vault, "r1", **CREATE)
    vault.server.write_queue = ["offline"]
    with pytest.raises(ValueError, match="may or may not have been saved"):
        await _approve(vault, request, **LOGIN)
    vault.server.online = True
    created = vault.server.ciphers[-1]
    # The person looks, finds the item and saves it again with an official client.
    vault.server.change(
        created["id"],
        name=enc_string(vault.server.org_key, b"Weather"),
        creationDate="2100-01-01T00:00:00.000000Z",
    )

    with pytest.raises(ValueError, match="let the agent link it"):
        await _approve(vault, request, **LOGIN)

    assert len(vault.server.ciphers) == 2
    assert not await vault.provider.credential_exists("weather", OWNER)


async def test_an_id_taken_meanwhile_creates_no_item(vault: _Env) -> None:
    request = await _request(vault, "r1", **CREATE)
    await _store(vault, "weather")

    with pytest.raises(ValueError, match="already exists"):
        await _approve(vault, request, **LOGIN)

    assert vault.server.writes == []
    assert (await _row(vault, "weather")).source == "builtin"


async def test_a_link_deleted_meanwhile_changes_no_item(vault: _Env) -> None:
    await _link(vault)
    request = await _request(vault, "r1", **MAIL)
    await vault.provider.delete_credential("mail", OWNER)

    with pytest.raises(ValueError, match="no longer stands for"):
        await _approve(vault, request, response_payload={"password": TYPED})

    assert vault.server.writes == []


async def test_an_empty_answer_writes_nothing(vault: _Env) -> None:
    request = await _request(vault, "r1", **CREATE)

    for payload in ({"username": "alice"}, {"username": "alice", "password": "  "}):
        with pytest.raises(ValueError, match="password"):
            await _approve(vault, request, response_payload=payload)
    await _approve(vault, request, "deny")

    assert vault.server.writes == []
    assert not await vault.provider.credential_exists("weather", OWNER)


@pytest.mark.parametrize("action", ["create", "update"])
async def test_a_controller_that_does_not_know_vault_writes_refuses_the_answer(
    vault: _Env, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    """During a rollout an older controller may get the form; to it every request is its own."""

    await _link(vault)
    request = await _request(vault, "r1", **(CREATE if action == "create" else MAIL))
    monkeypatch.setattr(notification_resolution, "VAULT_ITEM_KIND", "unknown to this controller")

    with pytest.raises(ValueError):
        await _approve(vault, request, **LOGIN)

    assert vault.server.writes == []
    assert not await vault.provider.credential_exists("weather", OWNER)
    assert (await _row(vault)).version == 1
    # The request waits for a controller that can answer it.
    monkeypatch.undo()
    await _approve(vault, request, **LOGIN)
    assert len(vault.server.writes) == 1


async def test_nobody_elses_vault_is_written(vault: _Env) -> None:
    """The payload of a request is data; the connection is looked up for the person who answers."""

    with pytest.raises(CredentialAccessError) as refused:
        await vault.provider.update_external_item(
            "bob@example.org",
            {"connection_id": "home", "item_id": vault.item_id},
            {"password": TYPED},
            vault="any",
            request_id="r1",
            expected_revision=None,
        )

    assert refused.value.code == "credential_source_not_allowed"
    assert vault.server.writes == []
