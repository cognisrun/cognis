"""What the Vaultwarden client writes, and how it settles a write whose answer got lost."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio

from cognis.providers.credentials import vaultwarden
from cognis.providers.credentials.vaultwarden import (
    VaultwardenAmbiguousFieldError,
    VaultwardenClient,
    VaultwardenFieldNotFoundError,
    VaultwardenItemChangedError,
    VaultwardenItemExistsError,
    VaultwardenItemNotFoundError,
    VaultwardenNewItem,
    VaultwardenNotWritableError,
    VaultwardenUnavailableError,
    VaultwardenWriteUncertainError,
    decrypt_enc_string,
)
from tests.unit.vaultwarden_fake import (
    COLLECTION_ID,
    FakeServer,
    enc_string,
    make_vaultwarden_client,
)

pytestmark = pytest.mark.asyncio

FRESH = timedelta(hours=1)
# After every item these tests make: the person was asked with all of them in the vault.
ASKED = datetime(2027, 1, 1, tzinfo=UTC)
LOGIN = VaultwardenNewItem(
    name="Weather",
    item_type="login",
    fields={"username": "alice", "password": "first-pw"},
    uri="https://weather.example.org",
)


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


@pytest_asyncio.fixture
async def client(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[VaultwardenClient]:
    monkeypatch.setattr(vaultwarden, "_WRITE_CHECK_DELAYS", (0.0, 0.0))
    client = make_vaultwarden_client(server)
    await client.unlock()
    yield client
    client.forget()


async def _reader(server: FakeServer) -> VaultwardenClient:
    """Another client, which knows only what the server holds."""

    reader = make_vaultwarden_client(server)
    await reader.unlock()
    return reader


async def _revision(client: VaultwardenClient, item_id: str) -> datetime | None:
    return (await client.get_item(item_id)).revision_date


@pytest.mark.parametrize("collection_id", [COLLECTION_ID, None])
async def test_a_new_login_is_readable_by_every_client(
    server: FakeServer, client: VaultwardenClient, collection_id: str | None
) -> None:
    created = await client.create_item(
        LOGIN, request_id="r1", requested_at=ASKED, collection_id=collection_id
    )

    for reader in (client, await _reader(server)):
        item = await reader.get_item(created.item_id)
        assert (item.name, item.item_type) == ("Weather", "login")
        assert item.uri_origins == ("https://weather.example.org",)
        assert item.collection_ids == ((collection_id,) if collection_id else ())
        assert await reader.resolve(created.item_id, "username") == "alice"
        assert await reader.resolve(created.item_id, "password") == "first-pw"
    # Nothing went over the wire in the clear.
    assert "first-pw" not in str(server.ciphers) and "Weather" not in str(server.ciphers)


async def test_a_text_becomes_a_secure_note(server: FakeServer, client: VaultwardenClient) -> None:
    note = VaultwardenNewItem("Door code", "secure_note", {"notes": "line 1\nline 2"})

    created = await client.create_item(note, request_id="r1", requested_at=ASKED)

    reader = await _reader(server)
    assert (await reader.get_item(created.item_id)).item_type == "secure_note"
    assert await reader.resolve(created.item_id, "notes") == "line 1\nline 2"


@pytest.mark.parametrize("lost", ["lost_answer", "lost_request"])
async def test_a_repeated_creation_never_makes_a_second_item(
    server: FakeServer, client: VaultwardenClient, lost: str
) -> None:
    server.write_queue = [lost]
    if lost == "lost_answer":
        first = await client.create_item(LOGIN, request_id="r1", requested_at=ASKED)
    else:
        with pytest.raises(VaultwardenUnavailableError):
            await client.create_item(LOGIN, request_id="r1", requested_at=ASKED)
        first = await client.create_item(LOGIN, request_id="r1", requested_at=ASKED)

    corrected = VaultwardenNewItem(
        LOGIN.name, LOGIN.item_type, {"username": "alice", "password": "second-pw"}, LOGIN.uri
    )
    # The person sends the same form again, from another replica and with a corrected value.
    again = await (await _reader(server)).create_item(
        corrected, request_id="r1", requested_at=ASKED
    )

    assert again.item_id == first.item_id
    assert len(server.ciphers) == 1
    assert await (await _reader(server)).resolve(first.item_id, "password") == "second-pw"
    # Another request is another item, even with the same content.
    other = await client.create_item(LOGIN, request_id="r2", requested_at=ASKED)
    assert other.item_id != first.item_id


async def test_a_repeated_creation_does_not_replace_what_another_client_set_since(
    server: FakeServer, client: VaultwardenClient
) -> None:
    note = VaultwardenNewItem("Door", "secure_note", {"notes": "first"})
    created = await client.create_item(note, request_id="r1", requested_at=ASKED)
    key = server.user_key
    server.change(created.item_id, notes=enc_string(key, b"theirs"))

    with pytest.raises(VaultwardenItemChangedError):
        await client.create_item(note, request_id="r1", requested_at=ASKED)

    assert decrypt_enc_string(server.cipher(created.item_id)["notes"], key) == b"theirs"
    assert len(server.ciphers) == 1


@pytest.mark.parametrize(("asked", "refused"), [("before", True), ("after", False)])
async def test_an_item_of_the_same_name_added_since_the_request_is_not_repeated(
    server: FakeServer, client: VaultwardenClient, asked: str, refused: bool
) -> None:
    """An official client encrypts the whole item anew, so nothing tells whose item it was."""

    created = await client.create_item(LOGIN, request_id="r1", requested_at=ASKED)
    server.change(created.item_id, name=enc_string(server.user_key, LOGIN.name.encode()))
    added = datetime.fromisoformat(server.cipher(created.item_id)["creationDate"])
    offset = timedelta(minutes=1 if asked == "after" else -1)

    async def again() -> None:
        await client.create_item(LOGIN, request_id="r1", requested_at=added + offset)

    if refused:
        with pytest.raises(VaultwardenItemExistsError):
            await again()
    else:
        # The item was there when the person was asked, and they agreed to a second one.
        await again()
    assert len(server.ciphers) == (1 if refused else 2)


@pytest.mark.parametrize("make", ["item_key_cipher", "legacy_cipher"])
async def test_a_change_keeps_everything_else_in_the_item(
    server: FakeServer, client: VaultwardenClient, make: str
) -> None:
    cipher = getattr(server, make)(
        name="Mail",
        login={"username": "alice", "password": "old-pw", "totp": "JBSWY3DPEHPK3PXP"},
        notes="kept",
        fields=[("api key", "old-key", 1), ("region", "eu", 0)],
    )
    cipher["login"]["fido2Credentials"] = [{"credentialId": "kept"}]
    cipher["passwordHistory"] = [{"password": f"older-{n}", "lastUsedDate": "x"} for n in range(5)]
    cipher["futureField"] = {"of": "another client"}
    item_id = server.add(cipher)
    before = dict(cipher), dict(cipher["login"])
    await client.ensure_fresh(FRESH)

    await client.update_item(
        item_id,
        {"password": "new-pw", "fields.api key": "new-key"},
        request_id="r1",
        expected_revision=await _revision(client, item_id),
    )

    for reader in (client, await _reader(server)):
        assert await reader.resolve(item_id, "password") == "new-pw"
        assert await reader.resolve(item_id, "fields.api key") == "new-key"
        assert await reader.resolve(item_id, "username") == "alice"
        assert await reader.resolve(item_id, "fields.region") == "eu"
        assert await reader.resolve(item_id, "notes") == "kept"
    stored = server.cipher(item_id)
    changed = {key for key in stored if stored[key] != before[0].get(key)}
    assert changed == {"login", "fields", "passwordHistory", "revisionDate"}
    login = stored["login"]
    assert {key for key in login if login[key] != before[1].get(key)} == {
        "password",
        "passwordRevisionDate",
    }
    # The previous password moved to the front of the history, which stays short.
    history = [entry["password"] for entry in stored["passwordHistory"]]
    assert history == [before[1]["password"], *(f"older-{n}" for n in range(4))]


async def test_an_item_that_changed_since_the_caller_saw_it_stays_as_it_is(
    server: FakeServer, client: VaultwardenClient
) -> None:
    item_id = server.add(server.legacy_cipher(login={"password": "old-pw"}))
    await client.ensure_fresh(FRESH)
    seen = await _revision(client, item_id)
    theirs = {"password": enc_string(server.org_key, b"their-pw"), "username": None, "uris": []}
    server.change(item_id, login=theirs)

    with pytest.raises(VaultwardenItemChangedError):
        await client.update_item(
            item_id, {"password": "ours"}, request_id="r1", expected_revision=seen
        )
    with pytest.raises(VaultwardenItemChangedError):
        await client.trash_item(item_id, expected_revision=seen)

    assert server.writes == []
    assert server.cipher(item_id)["login"] == theirs


async def test_a_client_that_is_faster_by_a_moment_wins(
    server: FakeServer, client: VaultwardenClient
) -> None:
    """Both read the same revision; the server refuses the second write."""

    item_id = server.add(server.legacy_cipher(login={"password": "old-pw"}))
    await client.ensure_fresh(FRESH)
    theirs = {"password": enc_string(server.org_key, b"their-pw"), "username": None, "uris": []}
    server.before_write = lambda: server.change(item_id, login=theirs)

    with pytest.raises(VaultwardenItemChangedError):
        await client.update_item(
            item_id,
            {"password": "ours"},
            request_id="r1",
            expected_revision=await _revision(client, item_id),
        )

    assert await (await _reader(server)).resolve(item_id, "password") == "their-pw"


@pytest.mark.parametrize("behavior", ["lost_answer", "lost_request"])
async def test_a_lost_answer_of_a_change_is_settled_by_the_vault(
    server: FakeServer, client: VaultwardenClient, behavior: str
) -> None:
    item_id = server.add(server.legacy_cipher(login={"password": "old-pw"}))
    await client.ensure_fresh(FRESH)
    seen = await _revision(client, item_id)
    server.write_queue = [behavior]

    async def write() -> None:
        await client.update_item(
            item_id, {"password": "new-pw"}, request_id="r1", expected_revision=seen
        )

    if behavior == "lost_answer":
        await write()
    else:
        with pytest.raises(VaultwardenUnavailableError):
            await write()
        assert await (await _reader(server)).resolve(item_id, "password") == "old-pw"
    # The same request again, still with the revision it saw at first.
    await write()

    assert await (await _reader(server)).resolve(item_id, "password") == "new-pw"
    assert len(server.cipher(item_id)["passwordHistory"]) == 1


@pytest.mark.parametrize("theirs", ["username", "password", "notes"])
async def test_a_repeated_change_does_not_replace_what_another_client_set_since(
    server: FakeServer, client: VaultwardenClient, theirs: str
) -> None:
    item_id = server.add(server.legacy_cipher(login={"username": "old", "password": "old-pw"}))
    await client.ensure_fresh(FRESH)
    seen = await _revision(client, item_id)

    async def write(password: str) -> None:
        await client.update_item(
            item_id,
            {"username": "alice", "password": password},
            request_id="r1",
            expected_revision=seen,
        )

    await write("first-pw")
    value = enc_string(server.org_key, b"theirs")
    if theirs == "notes":
        server.change(item_id, notes=value)
        # They changed something else, so the corrected form still goes in.
        await write("second-pw")
    else:
        server.change(item_id, login={**server.cipher(item_id)["login"], theirs: value})
        with pytest.raises(VaultwardenItemChangedError):
            await write("second-pw")

    reader = await _reader(server)
    assert await reader.resolve(item_id, theirs) == "theirs"
    if theirs == "notes":
        assert await reader.resolve(item_id, "password") == "second-pw"


@pytest.mark.parametrize("operation", ["create", "update", "trash"])
async def test_a_vault_that_dies_during_a_write_leaves_a_repeatable_unknown(
    server: FakeServer, client: VaultwardenClient, operation: str
) -> None:
    item_id = server.add(server.legacy_cipher(login={"password": "old-pw"}))
    await client.ensure_fresh(FRESH)
    seen = await _revision(client, item_id)

    async def write() -> None:
        if operation == "create":
            await client.create_item(LOGIN, request_id="r1", requested_at=ASKED)
        elif operation == "update":
            await client.update_item(
                item_id, {"password": "new-pw"}, request_id="r1", expected_revision=seen
            )
        else:
            await client.trash_item(item_id, expected_revision=seen)

    server.write_queue = ["offline"]
    with pytest.raises(VaultwardenWriteUncertainError):
        await write()
    # While it is down nothing is sent at all.
    sent = len(server.writes)
    with pytest.raises(VaultwardenUnavailableError):
        await write()
    assert len(server.writes) == sent

    server.online = True
    await write()

    assert len(server.ciphers) == (2 if operation == "create" else 1)
    if operation == "trash":
        assert server.cipher(item_id)["deletedDate"]
        with pytest.raises(VaultwardenItemNotFoundError):
            await client.get_item(item_id)


async def test_an_account_without_the_right_writes_nothing(
    server: FakeServer, client: VaultwardenClient
) -> None:
    view_only = server.add(server.legacy_cipher(login={"password": "pw"}, edit=False))
    hidden = server.add(server.legacy_cipher(login={"password": "pw"}, view_password=False))
    server.collections[0]["readOnly"] = True
    await client.ensure_fresh(FRESH)

    for item_id in (view_only, hidden):
        for field in ("password", "notes"):
            with pytest.raises(vaultwarden.VaultwardenError) as refused:
                await client.update_item(
                    item_id,
                    {field: "new"},
                    request_id="r1",
                    expected_revision=await _revision(client, item_id),
                )
            assert isinstance(
                refused.value,
                VaultwardenNotWritableError | vaultwarden.VaultwardenFieldNotPermittedError,
            )
    with pytest.raises(VaultwardenNotWritableError):
        await client.trash_item(view_only, expected_revision=await _revision(client, view_only))
    with pytest.raises(VaultwardenNotWritableError):
        await client.create_item(
            LOGIN, request_id="r1", requested_at=ASKED, collection_id=COLLECTION_ID
        )
    with pytest.raises(VaultwardenNotWritableError):
        await client.create_item(
            LOGIN, request_id="r1", requested_at=ASKED, collection_id="not-a-collection"
        )
    assert server.writes == []


async def test_a_field_that_is_not_exactly_one_is_never_written(
    server: FakeServer, client: VaultwardenClient
) -> None:
    login = server.add(
        server.legacy_cipher(
            login={"password": "pw", "totp": "JBSWY3DPEHPK3PXP"},
            fields=[("twice", "a", 0), ("twice", "b", 0)],
        )
    )
    note = server.add(server.legacy_cipher(cipher_type=2, notes="text"))
    await client.ensure_fresh(FRESH)

    for item_id, field, error in (
        (login, "fields.missing", VaultwardenFieldNotFoundError),
        (login, "fields.twice", VaultwardenAmbiguousFieldError),
        # A person asked for "otp" would type a code, not the seed.
        (login, "otp", VaultwardenFieldNotFoundError),
        (note, "password", VaultwardenFieldNotFoundError),
    ):
        with pytest.raises(error):
            await client.update_item(
                item_id, {field: "new"}, request_id="r1", expected_revision=None
            )
    assert server.writes == []
    # An empty user name is a field a login can still get.
    await client.update_item(
        login,
        {"username": "alice"},
        request_id="r1",
        expected_revision=await _revision(client, login),
    )
    assert await client.resolve(login, "username") == "alice"


async def test_nothing_is_replaced_without_knowing_what_the_caller_saw(
    server: FakeServer, client: VaultwardenClient
) -> None:
    item_id = server.add(server.legacy_cipher(login={"password": "pw"}))
    await client.ensure_fresh(FRESH)

    with pytest.raises(VaultwardenItemChangedError):
        await client.update_item(
            item_id, {"password": "new"}, request_id="r1", expected_revision=None
        )
    with pytest.raises(VaultwardenItemChangedError):
        await client.trash_item(item_id, expected_revision=None)

    assert server.writes == []


async def test_an_item_in_the_trash_is_not_changed_and_stays_there(
    server: FakeServer, client: VaultwardenClient
) -> None:
    item_id = server.add(server.legacy_cipher(login={"password": "pw"}, deleted=True))
    before: dict[str, Any] = dict(server.cipher(item_id))
    await client.ensure_fresh(FRESH)

    with pytest.raises(VaultwardenItemNotFoundError):
        await client.update_item(
            item_id, {"password": "new"}, request_id="r1", expected_revision=None
        )
    await client.trash_item(item_id, expected_revision=None)

    assert server.cipher(item_id) == before
    assert server.writes == []


async def test_the_encryption_is_the_one_every_client_reads() -> None:
    key = os.urandom(64)
    for text in ("", "x", "0123456789abcdef", "příliš žluťoučký 🔑"):
        encrypted = vaultwarden.encrypt_enc_string(text.encode(), key, mark=b"12345678")
        assert decrypt_enc_string(encrypted, key).decode() == text
        # Two writes of one value never look alike.
        assert encrypted != vaultwarden.encrypt_enc_string(text.encode(), key, mark=b"12345678")
