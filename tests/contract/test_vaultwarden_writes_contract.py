"""Contract test: what the Vaultwarden client writes into a real Vaultwarden.

Opt-in like ``test_vaultwarden_contract``, whose container and official ``bw`` CLI it uses.
``bw`` is the independent oracle: it reads what the client wrote, makes the concurrent change
and empties the trash. The outage tests freeze the server process, so a request can be lost
before or after the vault carried it out.
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio

from cognis.providers.credentials.vaultwarden import (
    VaultwardenClient,
    VaultwardenItem,
    VaultwardenItemChangedError,
    VaultwardenItemExistsError,
    VaultwardenItemNotFoundError,
    VaultwardenNewItem,
    VaultwardenNotWritableError,
    VaultwardenUnavailableError,
    VaultwardenWriteUncertainError,
)
from tests.contract.test_vaultwarden_contract import (
    COGNIS_PASSWORD,
    OWNER_PASSWORD,
    TOTP_URI,
    UNICODE_PASSWORD,
    Bw,
    Container,
    _login_item,
    _make_client,
    _start_container,
    _wait_until_alive,
)
from tests.contract.vaultwarden_support import Account, Org, VaultwardenAdmin

EDITABLE = "Can edit"
READABLE = "Can view"
HIDDEN = "Can edit, except passwords"
FRESH = timedelta(hours=1)


@dataclass
class WriteStack:
    container: Container
    account: Account
    org: Org
    owner_bw: Bw

    def item(self, item_id: str) -> dict[str, Any]:
        """An item as the official client of the organization owner shows it now."""

        self.owner_bw.run("sync")
        return dict(self.owner_bw.json("get", "item", item_id))

    def new_login(self, collection: str, name: str, **values: Any) -> str:
        return self.owner_bw.create_item(
            _login_item(
                name, org_id=self.org.id, collection=self.org.collections[collection], **values
            )
        )


@pytest.fixture(scope="module")
def stack() -> Iterator[WriteStack]:
    with contextlib.ExitStack() as cleanup:
        container = _start_container(cleanup)
        admin = VaultwardenAdmin(container.base_url, str(container.cert_path))
        cleanup.callback(admin.close)
        owner = Account("owner@example.org", OWNER_PASSWORD, kdf=0)
        member = Account("cognis@example.org", COGNIS_PASSWORD, kdf=0)
        for account in (owner, member):
            admin.register(account)
            admin.login(account)
        org = admin.create_organization(owner, "Contract Org", [EDITABLE, READABLE, HIDDEN])
        admin.add_confirmed_member(
            owner,
            org,
            member,
            [EDITABLE, READABLE, HIDDEN],
            hide_passwords_in=(HIDDEN,),
            editable_in=(EDITABLE, HIDDEN),
        )
        admin.issue_api_key(member)
        appdata = container.workdir / "bw-owner"
        appdata.mkdir()
        owner_bw = Bw(appdata, container.base_url, container.cert_path)
        owner_bw.login(owner.email, owner.password)
        owner_bw.unlock(owner.password)
        yield WriteStack(container, member, org, owner_bw)


class _Transport(httpx.AsyncBaseTransport):
    """Freezes the server around the next write, so its answer never arrives."""

    def __init__(self, container: Container) -> None:
        self._inner = httpx.AsyncHTTPTransport(verify=str(container.cert_path))
        self._container = container
        self.freeze: str | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        writes = request.method in {"POST", "PUT"} and "/api/ciphers" in request.url.path
        freeze, self.freeze = (self.freeze, None) if writes else (None, self.freeze)
        if freeze == "before":
            _docker("pause", self._container.name)
        response = await self._inner.handle_async_request(request)
        if freeze == "after":
            await response.aread()
            _docker("pause", self._container.name)
            raise httpx.ReadTimeout("timed out", request=request)
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def _docker(action: str, name: str) -> None:
    subprocess.run(["docker", action, name], capture_output=True, check=True)


@pytest_asyncio.fixture
async def client(stack: WriteStack) -> AsyncIterator[VaultwardenClient]:
    async with httpx.AsyncClient(verify=str(stack.container.cert_path), timeout=30) as http:
        unlocked = _make_client(stack.container, stack.account, COGNIS_PASSWORD, http)
        await unlocked.unlock()
        yield unlocked
        unlocked.forget()


async def _revision(client: VaultwardenClient, item_id: str) -> datetime | None:
    await client.ensure_fresh(FRESH)
    return (await client.get_item(item_id)).revision_date


async def test_the_official_client_reads_a_new_login(
    stack: WriteStack, client: VaultwardenClient
) -> None:
    created = await client.create_item(
        VaultwardenNewItem(
            "Přihlášení ✓",
            "login",
            {"username": "alice", "password": UNICODE_PASSWORD},
            "https://weather.example.org/login",
        ),
        request_id="create-1",
        requested_at=datetime.now(UTC),
        collection_id=stack.org.collections[EDITABLE],
    )

    # The answer of the write alone tells the client all it needs.
    assert created.collection_ids == (stack.org.collections[EDITABLE],)
    assert await client.resolve(created.item_id, "password") == UNICODE_PASSWORD
    seen = stack.item(created.item_id)
    assert (seen["name"], seen["type"]) == ("Přihlášení ✓", 1)
    assert seen["collectionIds"] == [stack.org.collections[EDITABLE]]
    login = seen["login"]
    assert (login["username"], login["password"]) == ("alice", UNICODE_PASSWORD)
    assert [entry["uri"] for entry in login["uris"]] == ["https://weather.example.org/login"]
    # The official client can work with the item like with its own.
    seen["login"]["password"] = "changed-by-bw"
    stack.owner_bw.edit_item(created.item_id, seen)
    await client.ensure_fresh(FRESH)
    assert await client.resolve(created.item_id, "password") == "changed-by-bw"


async def test_the_official_client_reads_a_new_note(
    stack: WriteStack, client: VaultwardenClient
) -> None:
    created = await client.create_item(
        VaultwardenNewItem("Door", "secure_note", {"notes": "first\nsecond"}),
        request_id="create-2",
        requested_at=datetime.now(UTC),
        collection_id=stack.org.collections[EDITABLE],
    )

    seen = stack.item(created.item_id)
    assert (seen["type"], seen["name"], seen["notes"]) == (2, "Door", "first\nsecond")


async def test_a_repeated_creation_leaves_an_item_the_official_client_saved_since_alone(
    stack: WriteStack, client: VaultwardenClient
) -> None:
    asked = datetime.now(UTC) - timedelta(minutes=1)

    async def create() -> VaultwardenItem:
        return await client.create_item(
            VaultwardenNewItem("Repeated", "login", {"username": "u", "password": "typed"}),
            request_id="create-again",
            requested_at=asked,
            collection_id=stack.org.collections[EDITABLE],
        )

    created = await create()
    assert (await create()).item_id == created.item_id
    item = stack.item(created.item_id)
    item["login"]["password"] = "theirs"
    stack.owner_bw.edit_item(created.item_id, item)

    # The official client encrypted the whole item anew.
    with pytest.raises(VaultwardenItemExistsError):
        await create()

    assert stack.item(created.item_id)["login"]["password"] == "theirs"
    named = [item for item in stack.owner_bw.json("list", "items") if item["name"] == "Repeated"]
    assert len(named) == 1


async def test_an_item_of_the_account_itself_stays_with_the_account(
    stack: WriteStack, client: VaultwardenClient
) -> None:
    created = await client.create_item(
        VaultwardenNewItem("Personal", "login", {"username": "me", "password": "mine"}),
        request_id="create-3",
        requested_at=datetime.now(UTC),
    )

    await client.ensure_fresh(FRESH)
    assert (await client.get_item(created.item_id)).collection_ids == ()
    assert await client.resolve(created.item_id, "password") == "mine"
    assert created.item_id not in {item["id"] for item in stack.owner_bw.json("list", "items")}


async def test_a_change_leaves_the_rest_of_an_official_item_alone(
    stack: WriteStack, client: VaultwardenClient
) -> None:
    item_id = stack.new_login(
        EDITABLE,
        "Mail",
        username="alice",
        password="first",
        uri="https://mail.example.org",
        totp=TOTP_URI,
        notes="kept note",
        fields=[
            {"name": "API key", "value": "old-key", "type": 1},
            {"name": "region", "value": "eu", "type": 0},
        ],
    )
    before = stack.item(item_id)

    for password in ("second", "third"):
        await client.update_item(
            item_id,
            {"password": password, "fields.API key": f"key of {password}"},
            request_id=f"update-{password}",
            expected_revision=await _revision(client, item_id),
        )

    after = stack.item(item_id)
    assert after["login"]["password"] == "third"
    assert [entry["value"] for entry in after["fields"]] == ["key of third", "eu"]
    assert [entry["password"] for entry in after["passwordHistory"]] == ["second", "first"]
    expected = {**before, "revisionDate": after["revisionDate"]}
    expected["passwordHistory"] = after["passwordHistory"]
    expected["fields"] = after["fields"]
    expected["login"] = {
        **before["login"],
        "password": "third",
        "passwordRevisionDate": after["login"]["passwordRevisionDate"],
    }
    assert after == expected


async def test_an_account_without_the_right_changes_nothing(
    stack: WriteStack, client: VaultwardenClient
) -> None:
    readable = stack.new_login(READABLE, "Readable", username="u", password="kept")
    hidden = stack.new_login(HIDDEN, "Hidden", username="u", password="kept")
    await client.ensure_fresh(FRESH)
    writable = {entry.collection_id: entry.writable for entry in await client.list_collections()}
    assert writable == {
        stack.org.collections[EDITABLE]: True,
        stack.org.collections[READABLE]: False,
        stack.org.collections[HIDDEN]: False,
    }

    with pytest.raises(VaultwardenNotWritableError):
        await client.create_item(
            VaultwardenNewItem("New", "login", {"password": "x"}),
            request_id="refused-1",
            requested_at=datetime.now(UTC),
            collection_id=stack.org.collections[READABLE],
        )
    for item_id in (readable, hidden):
        seen = await _revision(client, item_id)
        with pytest.raises(VaultwardenNotWritableError):
            await client.update_item(
                item_id, {"notes": "new"}, request_id="refused-2", expected_revision=seen
            )
        assert stack.item(item_id)["login"]["password"] == "kept"
        assert not stack.item(item_id).get("notes")
    seen = await _revision(client, readable)
    with pytest.raises(VaultwardenNotWritableError):
        await client.trash_item(readable, expected_revision=seen)
    assert readable in {item["id"] for item in stack.owner_bw.json("list", "items")}


async def test_the_server_itself_refuses_a_right_the_client_did_not_notice(
    stack: WriteStack, client: VaultwardenClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The right can end between the check and the write."""

    item_id = stack.new_login(READABLE, "Late", username="u", password="kept")
    seen = await _revision(client, item_id)
    read = client._read_item

    async def as_if_editable(wanted: str) -> dict[str, Any]:
        permissions = {"delete": True, "restore": True}
        return {**await read(wanted), "edit": True, "permissions": permissions}

    monkeypatch.setattr(client, "_read_item", as_if_editable)
    with pytest.raises(VaultwardenNotWritableError):
        await client.update_item(
            item_id, {"password": "new"}, request_id="refused-3", expected_revision=seen
        )
    with pytest.raises(VaultwardenNotWritableError):
        await client.trash_item(item_id, expected_revision=seen)

    assert stack.item(item_id)["login"]["password"] == "kept"


async def test_a_concurrent_change_of_the_same_item_is_kept(
    stack: WriteStack, client: VaultwardenClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    item_id = stack.new_login(EDITABLE, "Contested", username="u", password="first")
    seen = await _revision(client, item_id)

    def change(password: str) -> None:
        item = stack.item(item_id)
        item["login"]["password"] = password
        stack.owner_bw.edit_item(item_id, item)

    # Before the write: the client finds another revision than the person saw.
    change("theirs")
    with pytest.raises(VaultwardenItemChangedError):
        await client.update_item(
            item_id, {"password": "ours"}, request_id="contested-1", expected_revision=seen
        )
    assert stack.item(item_id)["login"]["password"] == "theirs"

    # During the write: the server refuses the older copy.
    seen = await _revision(client, item_id)
    send = client._send

    async def slower(*args: Any, **kwargs: Any) -> Any:
        await asyncio.to_thread(change, "theirs again")
        return await send(*args, **kwargs)

    await asyncio.sleep(1.5)  # the server takes copies up to a second old for current
    monkeypatch.setattr(client, "_send", slower)
    with pytest.raises(VaultwardenItemChangedError):
        await client.update_item(
            item_id, {"password": "ours"}, request_id="contested-2", expected_revision=seen
        )
    assert stack.item(item_id)["login"]["password"] == "theirs again"


async def test_an_item_goes_to_the_trash_and_comes_back(
    stack: WriteStack, client: VaultwardenClient
) -> None:
    item_id = stack.new_login(EDITABLE, "Old", username="u", password="kept")
    seen = await _revision(client, item_id)

    await client.trash_item(item_id, expected_revision=seen)
    await client.trash_item(item_id, expected_revision=seen)

    with pytest.raises(VaultwardenItemNotFoundError):
        await client.get_item(item_id)
    with pytest.raises(VaultwardenItemNotFoundError):
        await client.update_item(
            item_id, {"password": "x"}, request_id="trashed", expected_revision=None
        )
    stack.owner_bw.run("sync")
    assert item_id in {item["id"] for item in stack.owner_bw.json("list", "items", "--trash")}
    stack.owner_bw.run("restore", "item", item_id)
    restored = await _revision(client, item_id)
    assert await client.resolve(item_id, "password") == "kept"
    # What was allowed for the item before does not cover the restored one.
    assert restored != seen
    with pytest.raises(VaultwardenItemChangedError):
        await client.trash_item(item_id, expected_revision=seen)


@pytest.mark.parametrize("freeze", ["before", "after"])
@pytest.mark.parametrize("operation", ["create", "update", "trash"])
async def test_a_write_cut_off_by_an_outage_is_settled_by_repeating_it(
    stack: WriteStack, operation: str, freeze: str
) -> None:
    """``before``: the request waits in the frozen server and is carried out later, unseen."""

    name = f"{operation} {freeze}"
    item_id = stack.new_login(EDITABLE, f"Existing {name}", username="u", password="first")
    transport = _Transport(stack.container)
    async with httpx.AsyncClient(transport=transport, timeout=2) as http:
        client = _make_client(stack.container, stack.account, COGNIS_PASSWORD, http)
        await client.unlock()
        seen = await _revision(client, item_id)
        asked = datetime.now(UTC) - timedelta(minutes=1)

        async def write(password: str) -> None:
            if operation == "create":
                await client.create_item(
                    VaultwardenNewItem(name, "login", {"username": "u", "password": password}),
                    request_id=name,
                    requested_at=asked,
                    collection_id=stack.org.collections[EDITABLE],
                )
            elif operation == "update":
                await client.update_item(
                    item_id, {"password": password}, request_id=name, expected_revision=seen
                )
            else:
                await client.trash_item(item_id, expected_revision=seen)

        transport.freeze = freeze
        try:
            with pytest.raises(VaultwardenWriteUncertainError):
                await write("typed")
            with pytest.raises(VaultwardenUnavailableError):
                await write("typed")
        finally:
            _docker("unpause", stack.container.name)
        _wait_until_alive(stack.container.base_url, stack.container.cert_path)
        await asyncio.sleep(1)  # the request that waited in the server is carried out now
        await write("typed again")

    stack.owner_bw.run("sync")
    items = stack.owner_bw.json("list", "items")
    if operation == "create":
        [created] = [item for item in items if item["name"] == name]
        assert created["login"]["password"] == "typed again"
    elif operation == "update":
        assert stack.item(item_id)["login"]["password"] == "typed again"
    else:
        assert item_id not in {item["id"] for item in items}
        assert item_id in {item["id"] for item in stack.owner_bw.json("list", "items", "--trash")}
