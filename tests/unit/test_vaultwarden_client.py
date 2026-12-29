"""Offline tests for the Vaultwarden client against a fake Bitwarden server.

The fake server uses real EncString cryptography (built by the contract fixture
helpers), so these tests exercise the client's decryption paths without a network.
The real-server behavior is covered by ``tests/contract/test_vaultwarden_contract.py``.
"""

from __future__ import annotations

import asyncio
import base64
import os
import traceback
import types
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import httpx
import pytest

import cognis.providers.credentials.vaultwarden as vaultwarden_module
from cognis.providers.credentials.totp import totp_payload_from_uri
from cognis.providers.credentials.vaultwarden import (
    VaultwardenAmbiguousFieldError,
    VaultwardenAuthError,
    VaultwardenClient,
    VaultwardenConfigurationError,
    VaultwardenCryptoError,
    VaultwardenEndpoints,
    VaultwardenError,
    VaultwardenFieldNotFoundError,
    VaultwardenFieldNotPermittedError,
    VaultwardenItemNotFoundError,
    VaultwardenKeysChangedError,
    VaultwardenLockedError,
    VaultwardenProtocolError,
    VaultwardenSnapshotExpiredError,
    VaultwardenTotpError,
    VaultwardenUnavailableError,
    VaultwardenUnsupportedEncStringError,
)
from tests.contract.vaultwarden_support import b64, enc_string, stretch
from tests.unit.vaultwarden_fake import (
    CLIENT_SECRET,
    COLLECTION_ID,
    EMAIL,
    MASTER_PASSWORD,
    ORG_ID,
    PASSWORD_PLAINTEXT,
    FakeServer,
    make_vaultwarden_client,
)


def _endpoints(base_url: str) -> VaultwardenEndpoints:
    return VaultwardenEndpoints(identity=base_url, api=base_url, events=base_url)


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


@pytest.fixture
def make_client(server: FakeServer) -> Callable[..., VaultwardenClient]:
    def factory(**overrides: Any) -> VaultwardenClient:
        return make_vaultwarden_client(server, **overrides)

    return factory


async def unlocked(
    make_client: Callable[..., VaultwardenClient], **overrides: Any
) -> VaultwardenClient:
    client = make_client(**overrides)
    await client.unlock()
    return client


async def test_resolve_uses_item_key_and_org_key_and_list_has_no_values(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    keyed = server.add(
        server.item_key_cipher(
            name="Keyed",
            login={
                "username": "alice",
                "password": PASSWORD_PLAINTEXT,
                "uri": "https://a.test/login?token=uri-secret#frag",
            },
            notes="keyed note",
            fields=[("api token", "token-value-1", 1), ("flag", "true", 2), ("linked", None, 3)],
        )
    )
    legacy = server.add(server.legacy_cipher(name="Legacy", login={"password": "legacy-pw"}))
    ssh = server.add(
        server.item_key_cipher(
            name="Deploy key",
            cipher_type=5,
            ssh_key={"private": "PRIVATE-KEY-BODY", "public": "ssh-ed25519 AAAA"},
        )
    )
    note = server.add(server.item_key_cipher(name="Note", cipher_type=2, notes="secret note"))
    client = await unlocked(make_client)

    assert await client.resolve(keyed, "password") == PASSWORD_PLAINTEXT
    assert await client.resolve(keyed, "username") == "alice"
    assert await client.resolve(keyed, "notes") == "keyed note"
    assert await client.resolve(keyed, "fields.api token") == "token-value-1"
    assert await client.resolve(keyed, "fields.flag") == "true"
    assert await client.resolve(legacy, "password") == "legacy-pw"
    assert await client.resolve(ssh, "private_key") == "PRIVATE-KEY-BODY"
    assert await client.resolve(ssh, "public_key") == "ssh-ed25519 AAAA"
    assert await client.resolve(note, "notes") == "secret note"

    items = {item.item_id: item for item in await client.list_items()}
    assert items[keyed].name == "Keyed"
    assert items[keyed].item_type == "login"
    assert items[keyed].organization_id == ORG_ID
    assert items[keyed].collection_ids == (COLLECTION_ID,)
    assert items[keyed].uri_origins == ("https://a.test",)
    assert items[keyed].revision_date is not None
    assert items[keyed].field_names == (
        "fields.api token",
        "fields.flag",
        "notes",
        "password",
        "username",
    )
    assert items[ssh].item_type == "ssh_key"
    assert items[ssh].field_names == ("private_key", "public_key")
    assert items[note].item_type == "secure_note"
    assert items[note].field_names == ("notes",)
    rendered = repr(list(items.values()))
    for value in (PASSWORD_PLAINTEXT, "alice", "keyed note", "token-value-1", "PRIVATE-KEY-BODY"):
        assert value not in rendered


async def test_collection_names_are_decrypted_with_the_organization_key(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    server.collections = [
        {"id": "c-b", "organizationId": ORG_ID, "name": enc_string(server.org_key, b"Beta")},
        {"id": "c-a", "organizationId": ORG_ID, "name": enc_string(server.org_key, b"alpha")},
        # Not readable: encrypted under another key, an unknown organization, or no ID.
        {"id": "c-x", "organizationId": ORG_ID, "name": enc_string(os.urandom(64), b"Other")},
        {
            "id": "c-y",
            "organizationId": "unknown-org",
            "name": enc_string(server.org_key, b"Lost"),
        },
        {"organizationId": ORG_ID, "name": enc_string(server.org_key, b"Anonymous")},
    ]
    client = await unlocked(make_client)

    collections = await client.list_collections()

    assert [(c.collection_id, c.name, c.organization_id) for c in collections] == [
        ("c-a", "alpha", ORG_ID),
        ("c-b", "Beta", ORG_ID),
    ]
    assert client.status().collection_count == 5  # the count still covers every entry


async def test_deleted_and_unsupported_items_are_skipped(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    kept = server.add(server.item_key_cipher(name="Kept", login={"password": "x"}))
    server.add(server.item_key_cipher(name="Trashed", login={"password": "y"}, deleted=True))
    card = server.item_key_cipher(name="Card", cipher_type=3)
    server.add(card)
    client = await unlocked(make_client)

    assert [item.item_id for item in await client.list_items()] == [kept]
    with pytest.raises(VaultwardenItemNotFoundError):
        await client.resolve(card["id"], "notes")


async def test_missing_and_ambiguous_fields(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    item_id = server.add(
        server.item_key_cipher(
            login={"username": "alice"}, fields=[("dup", "one", 0), ("dup", "two", 0)]
        )
    )
    client = await unlocked(make_client)

    with pytest.raises(VaultwardenFieldNotFoundError):
        await client.resolve(item_id, "password")
    with pytest.raises(VaultwardenFieldNotFoundError):
        await client.resolve(item_id, "otp")
    with pytest.raises(VaultwardenAmbiguousFieldError):
        await client.resolve(item_id, "fields.dup")
    with pytest.raises(VaultwardenItemNotFoundError):
        await client.resolve("missing", "password")


def _b32(seed: bytes) -> str:
    return base64.b32encode(seed).decode()


# RFC 6238 appendix B seeds (ASCII) and vectors.
SEED_SHA1 = b"12345678901234567890"
SEED_SHA256 = b"12345678901234567890123456789012"
SEED_SHA512 = b"1234567890123456789012345678901234567890123456789012345678901234"


@pytest.mark.parametrize(
    ("totp_value", "now", "expected"),
    [
        (f"otpauth://totp/x?secret={_b32(SEED_SHA1)}&digits=8&period=30", 59, "94287082"),
        (
            f"otpauth://totp/x?secret={_b32(SEED_SHA256)}&digits=8&algorithm=SHA256",
            59,
            "46119246",
        ),
        (
            f"otpauth://totp/x?secret={_b32(SEED_SHA512)}&digits=8&algorithm=SHA512",
            59,
            "90693936",
        ),
        (_b32(SEED_SHA1), 1111111109, "081804"),
        # period=60 at t=59 is still counter 0: HOTP(0) from RFC 4226 appendix D.
        (f"otpauth://totp/x?secret={_b32(SEED_SHA1)}&period=60", 59, "755224"),
        (" ".join(_b32(SEED_SHA1).lower()[i : i + 4] for i in range(0, 32, 4)), 59, "287082"),
    ],
)
async def test_otp_matches_rfc_6238_vectors(
    server: FakeServer,
    make_client: Callable[..., VaultwardenClient],
    monkeypatch: pytest.MonkeyPatch,
    totp_value: str,
    now: int,
    expected: str,
) -> None:
    item_id = server.add(server.item_key_cipher(login={"totp": totp_value}))
    client = await unlocked(make_client)
    monkeypatch.setattr("cognis.providers.credentials.totp.time.time", lambda: now)

    assert await client.resolve(item_id, "otp") == expected


async def test_otp_seed_is_never_a_resolvable_or_listed_field(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    seed = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    item_id = server.add(server.item_key_cipher(login={"totp": seed}))
    client = await unlocked(make_client)

    for field in ("totp", "seed", "secret"):
        with pytest.raises(VaultwardenFieldNotFoundError):
            await client.resolve(item_id, field)
    assert (await client.list_items())[0].field_names == ("otp",)
    assert await client.resolve(item_id, "otp") != seed


@pytest.mark.parametrize(
    "totp_value", ["steam://GEZDGNBVGY3TQOJQ", "otpauth://hotp/x?secret=GEZDGNBVGY3TQOJQ", "!!!"]
)
async def test_unusable_totp_raises_typed_error_without_the_secret(
    server: FakeServer, make_client: Callable[..., VaultwardenClient], totp_value: str
) -> None:
    item_id = server.add(server.item_key_cipher(login={"totp": totp_value}))
    client = await unlocked(make_client)

    with pytest.raises(VaultwardenTotpError) as excinfo:
        await client.resolve(item_id, "otp")
    assert totp_value not in str(excinfo.value)


def test_otpauth_uri_parsing() -> None:
    assert totp_payload_from_uri(
        "otpauth://totp/Example:alice?secret=ABCD&digits=8&period=60&algorithm=SHA256&issuer=E"
    ) == {"secret": "ABCD", "digits": "8", "period": "60", "algorithm": "SHA256"}
    assert totp_payload_from_uri("  ABCD EFGH ") == {"secret": "ABCD EFGH"}


async def test_mac_failure_is_a_crypto_error_not_a_value(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    cipher = server.item_key_cipher(login={"password": PASSWORD_PLAINTEXT})
    prefix, _, body = cipher["login"]["password"].partition(".")
    iv, ciphertext, mac = body.split("|")
    flipped_mac = bytearray(base64.b64decode(mac))
    flipped_mac[0] ^= 0x01
    cipher["login"]["password"] = f"{prefix}.{iv}|{ciphertext}|{b64(bytes(flipped_mac))}"
    item_id = server.add(cipher)
    client = await unlocked(make_client)

    with pytest.raises(VaultwardenCryptoError, match="MAC verification failed") as excinfo:
        await client.resolve(item_id, "password")
    assert PASSWORD_PLAINTEXT not in str(excinfo.value)


async def test_tampered_ciphertext_fails_the_mac_before_decryption(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    cipher = server.item_key_cipher(login={"password": PASSWORD_PLAINTEXT})
    prefix, _, body = cipher["login"]["password"].partition(".")
    iv, ciphertext, mac = body.split("|")
    flipped = bytearray(base64.b64decode(ciphertext))
    flipped[0] ^= 0x01
    cipher["login"]["password"] = f"{prefix}.{iv}|{b64(bytes(flipped))}|{mac}"
    item_id = server.add(cipher)
    client = await unlocked(make_client)

    with pytest.raises(VaultwardenCryptoError, match="MAC verification failed"):
        await client.resolve(item_id, "password")


@pytest.mark.parametrize("enc_type", [0, 1, 3, 5, 6, 7, 99])
async def test_unknown_enc_string_type_is_an_explicit_error(
    server: FakeServer, make_client: Callable[..., VaultwardenClient], enc_type: int
) -> None:
    cipher = server.item_key_cipher(login={"password": PASSWORD_PLAINTEXT})
    _, _, body = cipher["login"]["password"].partition(".")
    cipher["login"]["password"] = f"{enc_type}.{body}"
    item_id = server.add(cipher)
    client = await unlocked(make_client)

    with pytest.raises(VaultwardenUnsupportedEncStringError, match=f"type {enc_type}"):
        await client.resolve(item_id, "password")


@pytest.mark.parametrize("break_with", ["unsupported_type", "bad_mac"])
async def test_unreadable_item_is_skipped_and_counted(
    server: FakeServer,
    make_client: Callable[..., VaultwardenClient],
    caplog: pytest.LogCaptureFixture,
    break_with: str,
) -> None:
    good = server.add(server.item_key_cipher(name="Good", login={"password": "good-pw"}))
    broken = server.item_key_cipher(name="Broken", login={"password": "broken-pw"})
    prefix, _, body = broken["name"].partition(".")
    if break_with == "unsupported_type":
        broken["name"] = f"6.{body}"
    else:
        iv, ciphertext, mac = body.split("|")
        flipped = bytearray(base64.b64decode(mac))
        flipped[0] ^= 0x01
        broken["name"] = f"{prefix}.{iv}|{ciphertext}|{b64(bytes(flipped))}"
    broken_id = server.add(broken)
    with caplog.at_level("WARNING"):
        client = await unlocked(make_client)

    assert [item.item_id for item in await client.list_items()] == [good]
    assert client.status().unreadable_items == 1
    assert await client.resolve(good, "password") == "good-pw"
    with pytest.raises(VaultwardenCryptoError) as excinfo:
        await client.resolve(broken_id, "password")
    assert "broken-pw" not in str(excinfo.value)
    warnings = [record for record in caplog.records if "unreadable" in record.getMessage()]
    assert len(warnings) == 1
    logged = repr(warnings[0].__dict__)
    assert broken_id not in logged
    assert good not in logged
    assert "VaultwardenCryptoError" in logged or "VaultwardenUnsupportedEncStringError" in logged
    assert "broken-pw" not in logged

    # a later sync reports the new count
    server.ciphers.remove(broken)
    server.revision += 1
    status = await client.ensure_fresh(timedelta(hours=24))
    assert status.unreadable_items == 0


async def test_status_reports_staleness_and_no_unreadable_items_by_default(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    server.add(server.item_key_cipher(login={"password": "x"}))
    client = await unlocked(make_client)

    assert not client.status().stale
    assert client.status().unreadable_items == 0
    server.online = False
    await client.ensure_fresh(timedelta(hours=24))
    assert client.status().stale


async def test_view_password_false_hides_password_and_otp_without_decrypting(
    server: FakeServer,
    make_client: Callable[..., VaultwardenClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    restricted = server.add(
        server.item_key_cipher(
            name="Restricted",
            login={"username": "alice", "password": PASSWORD_PLAINTEXT, "totp": "JBSWY3DPEHPK3PXP"},
            fields=[("note", "visible-custom", 0)],
            view_password=False,
        )
    )
    client = await unlocked(make_client)

    assert (await client.list_items())[0].field_names == ("fields.note", "username")
    assert await client.resolve(restricted, "username") == "alice"
    assert await client.resolve(restricted, "fields.note") == "visible-custom"

    def forbidden(*args: object, **kwargs: object) -> bytes:
        raise AssertionError("must not decrypt a protected field")

    monkeypatch.setattr(vaultwarden_module, "decrypt_enc_string", forbidden)
    for field in ("password", "otp"):
        with pytest.raises(VaultwardenFieldNotPermittedError) as excinfo:
            await client.resolve(restricted, field)
        assert PASSWORD_PLAINTEXT not in str(excinfo.value)


async def test_missing_view_password_flag_fails_closed(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    cipher = server.item_key_cipher(login={"username": "alice", "password": "pw"})
    del cipher["viewPassword"]
    item_id = server.add(cipher)
    client = await unlocked(make_client)

    with pytest.raises(VaultwardenFieldNotPermittedError):
        await client.resolve(item_id, "password")


async def test_wrong_master_password_is_a_crypto_error_without_the_password(
    make_client: Callable[..., VaultwardenClient],
) -> None:
    client = make_client(master_password="wrong-master-password-0c2d")

    with pytest.raises(VaultwardenCryptoError) as excinfo:
        await client.unlock()
    assert "wrong-master-password-0c2d" not in str(excinfo.value)
    assert not client.is_unlocked


async def test_rejected_api_key_is_an_auth_error_without_the_secret(
    make_client: Callable[..., VaultwardenClient],
) -> None:
    client = make_client(client_secret="bad-client-secret-5e6f")

    with pytest.raises(VaultwardenAuthError) as excinfo:
        await client.unlock()
    assert "bad-client-secret-5e6f" not in str(excinfo.value)
    assert "Incorrect" not in str(excinfo.value)


async def test_server_error_body_is_not_in_the_exception(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    server.failure_body = "internal detail leak-marker-8a9b"
    client = make_client()

    with pytest.raises(VaultwardenUnavailableError) as excinfo:
        await client.unlock()
    assert "leak-marker-8a9b" not in str(excinfo.value)


async def test_unexpected_body_is_a_protocol_error_without_the_body(
    make_client: Callable[..., VaultwardenClient],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not json leak-marker-1d2e")

    client = make_client(http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    with pytest.raises(VaultwardenProtocolError) as excinfo:
        await client.unlock()
    assert "leak-marker-1d2e" not in str(excinfo.value)


async def test_secrets_are_not_kept_or_exposed_after_unlock(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    server.add(server.item_key_cipher(login={"password": PASSWORD_PLAINTEXT}))
    client = await unlocked(make_client)

    assert MASTER_PASSWORD not in [value for value in vars(client).values()]
    assert MASTER_PASSWORD not in repr(client)
    assert CLIENT_SECRET not in repr(client)
    # unlocking again does not need the dropped master password
    await client.unlock()


async def test_reads_before_unlock_are_rejected(
    make_client: Callable[..., VaultwardenClient],
) -> None:
    client = make_client()

    with pytest.raises(VaultwardenLockedError):
        await client.list_items()
    with pytest.raises(VaultwardenLockedError):
        await client.resolve("x", "password")
    with pytest.raises(VaultwardenLockedError):
        await client.ensure_fresh(timedelta(hours=1))


async def test_ensure_fresh_resyncs_only_when_the_revision_changed(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "old-password"}))
    client = await unlocked(make_client)
    assert server.sync_calls == 1

    status = await client.ensure_fresh(timedelta(hours=24))
    assert not status.stale
    assert server.sync_calls == 1

    server.ciphers[0] = {
        **server.item_key_cipher(login={"password": "new-password"}),
        "id": item_id,
    }
    server.revision += 1
    status = await client.ensure_fresh(timedelta(hours=24))
    assert not status.stale
    assert server.sync_calls == 2
    assert await client.resolve(item_id, "password") == "new-password"


async def test_expired_access_token_is_refreshed_once(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    server.add(server.item_key_cipher(login={"password": "x"}))
    client = await unlocked(make_client)
    calls = server.token_calls
    server.reject_next_api_call = True

    await client.ensure_fresh(timedelta(hours=24))
    assert server.token_calls == calls + 1


async def test_unreachable_server_serves_stale_snapshot_within_max_stale(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "cached-password"}))
    client = await unlocked(make_client)
    server.online = False

    status = await client.ensure_fresh(timedelta(hours=24))
    assert status.stale
    assert await client.resolve(item_id, "password") == "cached-password"


async def test_expired_snapshot_is_unreadable_until_the_next_successful_verification(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "cached-password"}))
    client = await unlocked(make_client)
    server.online = False

    with pytest.raises(VaultwardenSnapshotExpiredError):
        await client.ensure_fresh(timedelta(0))
    with pytest.raises(VaultwardenSnapshotExpiredError):
        await client.resolve(item_id, "password")
    with pytest.raises(VaultwardenSnapshotExpiredError):
        await client.list_items()
    with pytest.raises(VaultwardenSnapshotExpiredError):
        client.status()
    # A generous max_stale does not revive it while Vaultwarden is still unreachable.
    with pytest.raises(VaultwardenSnapshotExpiredError):
        await client.ensure_fresh(timedelta(hours=24))
    with pytest.raises(VaultwardenSnapshotExpiredError):
        await client.resolve(item_id, "password")

    server.online = True
    status = await client.ensure_fresh(timedelta(hours=24))
    assert not status.stale
    assert await client.resolve(item_id, "password") == "cached-password"


@pytest.mark.parametrize("failure", ["malformed_sync", "undecryptable_org_key"])
async def test_failing_resync_does_not_extend_the_snapshot_validity(
    server: FakeServer,
    make_client: Callable[..., VaultwardenClient],
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "cached-password"}))
    clock = [1000.0]
    # Replace the module's `time` (not the global function) so the event loop clock is untouched.
    monkeypatch.setattr(
        vaultwarden_module, "time", types.SimpleNamespace(monotonic=lambda: clock[0])
    )
    client = await unlocked(make_client)
    verified_at = client.status().verified_at
    server.revision += 1  # the account changed, so every call attempts a re-sync
    if failure == "malformed_sync":
        server.sync_ciphers = "not-a-list"
    else:
        server.wrapped_org_key = "4." + b64(os.urandom(256))
    max_stale = timedelta(hours=24)

    clock[0] += 3600
    status = await client.ensure_fresh(max_stale)
    assert status.stale
    assert status.verified_at == verified_at
    assert status.age == timedelta(hours=1)
    assert await client.resolve(item_id, "password") == "cached-password"

    # repeated failures do not move the verification time either
    clock[0] += 12 * 3600
    status = await client.ensure_fresh(max_stale)
    assert status.stale
    assert status.age == timedelta(hours=13)
    assert client.status().stale

    clock[0] += 12 * 3600
    with pytest.raises(VaultwardenSnapshotExpiredError):
        await client.ensure_fresh(max_stale)
    with pytest.raises(VaultwardenSnapshotExpiredError):
        await client.resolve(item_id, "password")
    with pytest.raises(VaultwardenSnapshotExpiredError):
        await client.list_items()
    with pytest.raises(VaultwardenSnapshotExpiredError):
        client.status()

    # once Vaultwarden answers correctly again the snapshot is verified and readable
    server.sync_ciphers = None
    server.wrapped_org_key = server.good_wrapped_org_key
    status = await client.ensure_fresh(max_stale)
    assert not status.stale
    assert await client.resolve(item_id, "password") == "cached-password"


@pytest.mark.parametrize("denied_status", [401, 403])
async def test_denied_api_call_is_never_served_stale(
    server: FakeServer, make_client: Callable[..., VaultwardenClient], denied_status: int
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "cached-password"}))
    client = await unlocked(make_client)
    server.api_status = denied_status

    with pytest.raises(VaultwardenAuthError):
        await client.ensure_fresh(timedelta(hours=24))
    with pytest.raises(VaultwardenAuthError):
        await client.resolve(item_id, "password")
    with pytest.raises(VaultwardenAuthError):
        await client.list_items()
    with pytest.raises(VaultwardenAuthError):
        client.status()

    server.api_status = 200
    await client.ensure_fresh(timedelta(hours=24))
    assert await client.resolve(item_id, "password") == "cached-password"


async def test_403_is_terminal_and_not_retried(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "cached-password"}))
    client = await unlocked(make_client)
    tokens, calls = server.token_calls, server.api_calls
    server.api_queue = ["403"]

    with pytest.raises(VaultwardenAuthError, match="403"):
        await client.ensure_fresh(timedelta(hours=24))
    assert server.token_calls == tokens  # no token renewal, no retry
    assert server.api_calls == calls + 1
    with pytest.raises(VaultwardenAuthError):
        await client.resolve(item_id, "password")


async def test_401_then_failed_token_renewal_is_an_auth_error(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "cached-password"}))
    client = await unlocked(make_client)
    server.api_queue = ["401"]
    server.token_status = 503

    with pytest.raises(VaultwardenAuthError) as excinfo:
        await client.ensure_fresh(timedelta(hours=24))
    assert not isinstance(excinfo.value, VaultwardenUnavailableError)
    with pytest.raises(VaultwardenAuthError):
        await client.resolve(item_id, "password")


@pytest.mark.parametrize("retry_failure", ["503", "timeout", "malformed", "401", "403"])
async def test_failure_of_the_retried_request_after_a_401_is_an_auth_error_never_stale(
    server: FakeServer, make_client: Callable[..., VaultwardenClient], retry_failure: str
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "cached-password"}))
    client = await unlocked(make_client)
    server.api_queue = ["401", retry_failure]  # rejected, renewal succeeds, retry fails

    with pytest.raises(VaultwardenAuthError) as excinfo:
        await client.ensure_fresh(timedelta(hours=24))
    assert not isinstance(excinfo.value, VaultwardenUnavailableError)
    assert CLIENT_SECRET not in str(excinfo.value)
    for read in (client.list_items(), client.resolve(item_id, "password")):
        with pytest.raises(VaultwardenAuthError):
            await read
    with pytest.raises(VaultwardenAuthError):
        client.status()


@pytest.mark.parametrize("retried_sync", ["empty_object", "bad_org_key", "malformed", "503"])
async def test_any_failure_after_a_401_in_the_sync_attempt_is_an_auth_error(
    server: FakeServer, make_client: Callable[..., VaultwardenClient], retried_sync: str
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "cached-password"}))
    client = await unlocked(make_client)
    verified_at = client.status().verified_at
    server.revision += 1  # a re-sync is needed
    # revision ok, sync rejected (401), token renewal succeeds, the retried sync is broken
    server.api_queue = ["pass", "401", retried_sync]

    with pytest.raises(VaultwardenAuthError) as excinfo:
        await client.ensure_fresh(timedelta(hours=24))
    assert not isinstance(excinfo.value, VaultwardenUnavailableError)
    _assert_clean_chain(excinfo.value)
    for read in (client.list_items(), client.resolve(item_id, "password")):
        with pytest.raises(VaultwardenAuthError):
            await read
    with pytest.raises(VaultwardenAuthError):
        client.status()

    # the attempt recovers only when the whole refresh succeeds
    status = await client.ensure_fresh(timedelta(hours=24))
    assert not status.stale
    assert status.verified_at > verified_at
    assert await client.resolve(item_id, "password") == "cached-password"


@pytest.mark.parametrize("rejected_call", ["revision", "sync"])
async def test_cancellation_after_a_401_blocks_reads_with_an_auth_error(
    server: FakeServer, make_client: Callable[..., VaultwardenClient], rejected_call: str
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "cached-password"}))
    client = await unlocked(make_client)
    server.revision += 1  # a re-sync is needed
    # 401 on the revision call, or revision ok and 401 on the sync; the renewal then hangs
    server.api_queue = ["401"] if rejected_call == "revision" else ["pass", "401"]
    # Token calls: the sync attempt renews once before the sync, so the renewal that follows
    # the 401 is the first (revision) or the second (sync) call of the attempt.
    server.token_gate = asyncio.Event()
    server.token_gate_call = server.token_calls + (1 if rejected_call == "revision" else 2)
    server.token_entered.clear()
    task = asyncio.create_task(client.ensure_fresh(timedelta(hours=24)))
    await asyncio.wait_for(server.token_entered.wait(), 5)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    for read in (client.list_items(), client.resolve(item_id, "password")):
        with pytest.raises(VaultwardenAuthError):
            await read
    with pytest.raises(VaultwardenAuthError):
        client.status()
    # the lock was released, and an outage during the next attempt must not serve stale data
    server.token_gate = None
    server.online = False
    with pytest.raises(VaultwardenAuthError):
        await client.ensure_fresh(timedelta(hours=24))
    with pytest.raises(VaultwardenAuthError):
        await client.resolve(item_id, "password")

    server.online = True
    status = await client.ensure_fresh(timedelta(hours=24))
    assert not status.stale
    assert await client.resolve(item_id, "password") == "cached-password"


async def test_cancellation_without_a_401_keeps_the_snapshot_readable(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "cached-password"}))
    client = await unlocked(make_client)
    server.revision += 1
    server.sync_gate = asyncio.Event()
    task = asyncio.create_task(client.ensure_fresh(timedelta(hours=24)))
    await asyncio.wait_for(server.sync_entered.wait(), 5)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert await client.resolve(item_id, "password") == "cached-password"
    assert not client.status().stale


async def test_the_401_rule_does_not_leak_into_the_next_attempt(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "cached-password"}))
    client = await unlocked(make_client)
    server.api_queue = ["401"]
    await client.ensure_fresh(timedelta(hours=24))  # recovered after one 401

    server.online = False
    status = await client.ensure_fresh(timedelta(hours=24))
    assert status.stale  # an ordinary outage again, not an auth failure
    assert await client.resolve(item_id, "password") == "cached-password"


async def test_a_successful_retry_after_a_401_recovers(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "cached-password"}))
    client = await unlocked(make_client)
    tokens = server.token_calls
    server.api_queue = ["401"]

    status = await client.ensure_fresh(timedelta(hours=24))
    assert not status.stale
    assert server.token_calls == tokens + 1
    assert await client.resolve(item_id, "password") == "cached-password"


async def test_revoked_api_key_is_not_masked_by_the_stale_snapshot(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    server.add(server.item_key_cipher(login={"password": "x"}))
    client = await unlocked(make_client)
    server.revision += 1
    server.token_status = 400

    with pytest.raises(VaultwardenAuthError):
        await client.ensure_fresh(timedelta(hours=24))


@pytest.mark.parametrize(
    "base_url",
    [
        "http://vault.example.org",
        "ftp://vault.example.org",
        "vault.example.org",
        "https://user:pw-in-url@vault.example.org",
        "https://token-in-url@vault.example.org",
        "https://vault.example.org?x=1",
    ],
)
async def test_unsafe_base_url_is_rejected_before_anything_is_sent(
    make_client: Callable[..., VaultwardenClient], base_url: str
) -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(500)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(VaultwardenConfigurationError) as excinfo:
        make_client(endpoints=_endpoints(base_url), http_client=http)
    assert "pw-in-url" not in str(excinfo.value)
    assert "token-in-url" not in str(excinfo.value)
    assert sent == []


@pytest.mark.parametrize(
    "base_url",
    ["https://user:pw-in-url@vault.example.org", "https://token-in-url@vault.example.org"],
)
async def test_credentials_in_base_url_are_rejected(
    make_client: Callable[..., VaultwardenClient], base_url: str
) -> None:
    with pytest.raises(VaultwardenConfigurationError, match="credentials") as excinfo:
        make_client(endpoints=_endpoints(base_url))
    assert "in-url" not in str(excinfo.value)


def _assert_redacted(text: str, server: FakeServer, *extra: str) -> None:
    forbidden = [
        CLIENT_SECRET,
        MASTER_PASSWORD,
        PASSWORD_PLAINTEXT,
        base64.b64encode(server.user_key).decode(),
        base64.b64encode(server.org_key).decode(),
        server.user_key.hex(),
        server.org_key.hex(),
        EMAIL,
        *extra,
    ]
    for value in forbidden:
        assert value not in text


def _traceback_text(error: BaseException) -> str:
    return "".join(traceback.format_exception(error))


async def test_tracebacks_and_reprs_contain_no_secret_material(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    item_id = server.add(
        server.item_key_cipher(
            name="Redaction",
            login={"password": PASSWORD_PLAINTEXT, "uri": "https://a.test/p?token=uri-secret"},
        )
    )
    leak = f"leak-{CLIENT_SECRET}-{MASTER_PASSWORD}"

    # authentication failure: the fake server echoes the secret in its response body
    auth_client = make_client(client_secret="wrong-" + CLIENT_SECRET)
    with pytest.raises(VaultwardenAuthError) as auth_error:
        await auth_client.unlock()
    _assert_redacted(_traceback_text(auth_error.value), server, "wrong-" + CLIENT_SECRET)

    # network failure: the transport error text carries secrets and the URL
    def broken_network(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url} {leak}", request=request)

    network_client = make_client(
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(broken_network))
    )
    with pytest.raises(VaultwardenUnavailableError) as network_error:
        await network_client.unlock()
    text = _traceback_text(network_error.value)
    _assert_redacted(text, server, leak, "vault.example.org")
    assert "ConnectError" in text

    # parse failure: the body carries secrets
    def broken_body(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=f"not json {leak}")

    parse_client = make_client(
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(broken_body))
    )
    with pytest.raises(VaultwardenProtocolError) as parse_error:
        await parse_client.unlock()
    _assert_redacted(_traceback_text(parse_error.value), server, leak)

    # crypto failure on a value
    client = await unlocked(make_client)
    assert (await client.list_items())[0].uri_origins == ("https://a.test",)
    cipher = client._snapshot.ciphers[item_id]  # type: ignore[union-attr]
    prefix, _, body = cipher["login"]["password"].partition(".")
    iv, ciphertext, _mac = body.split("|")
    cipher["login"]["password"] = f"{prefix}.{iv}|{ciphertext}|{b64(bytes(32))}"
    with pytest.raises(VaultwardenCryptoError) as crypto_error:
        await client.resolve(item_id, "password")
    _assert_redacted(_traceback_text(crypto_error.value), server)

    for rendered in (
        repr(client),
        repr(client._snapshot),
        repr(await client.list_items()),
        repr(client.status()),
    ):
        _assert_redacted(rendered, server, "uri-secret", "token=")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: c.__setitem__("login", "not-a-dict"),
        lambda c: c["login"].__setitem__("uris", "not-a-list"),
        lambda c: c["login"].__setitem__("uris", ["not-a-dict"]),
        lambda c: c["login"].__setitem__("username", 42),
        lambda c: c.__setitem__("fields", [{"name": 1, "value": "x", "type": 0}]),
        lambda c: c.__setitem__("fields", "nope"),
        lambda c: c.__setitem__("collectionIds", [1, 2]),
        lambda c: c.__setitem__("collectionIds", "nope"),
        lambda c: c.__setitem__("name", {"x": 1}),
        lambda c: c.__setitem__("revisionDate", "not a date"),
        lambda c: c.__setitem__("key", 5),
        lambda c: c.__setitem__("organizationId", ["x"]),
    ],
)
async def test_malformed_item_shape_is_isolated(
    server: FakeServer, make_client: Callable[..., VaultwardenClient], mutate: Callable[..., Any]
) -> None:
    good = server.add(server.item_key_cipher(name="Good", login={"password": "good-pw"}))
    bad_cipher = server.item_key_cipher(
        name="Bad", login={"username": "u", "uri": "https://a.test"}, fields=[("f", "v", 0)]
    )
    mutate(bad_cipher)
    bad = server.add(bad_cipher)
    client = await unlocked(make_client)

    assert [item.item_id for item in await client.list_items()] == [good]
    assert client.status().unreadable_items == 1
    with pytest.raises(VaultwardenCryptoError):
        await client.resolve(bad, "username")


async def test_entries_without_an_id_are_counted_not_fatal(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    good = server.add(server.item_key_cipher(name="Good", login={"password": "x"}))
    server.sync_ciphers = [*server.ciphers, "garbage", {"type": 1}, {"id": 7, "type": 1}]
    client = await unlocked(make_client)

    assert [item.item_id for item in await client.list_items()] == [good]
    assert client.status().unreadable_items == 3


async def test_resolve_crypto_failure_marks_the_item_unreadable(
    server: FakeServer,
    make_client: Callable[..., VaultwardenClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    good = server.add(server.item_key_cipher(name="Good", login={"password": "good-pw"}))
    cipher = server.item_key_cipher(name="Flaky", login={"username": "u", "password": "pw"})
    flaky = server.add(cipher)
    # the name decrypts, so the item is listed at first; the password value is corrupt
    prefix, _, body = cipher["login"]["password"].partition(".")
    iv, ciphertext, _ = body.split("|")
    cipher["login"]["password"] = f"{prefix}.{iv}|{ciphertext}|{b64(bytes(32))}"
    client = await unlocked(make_client)
    assert {item.item_id for item in await client.list_items()} == {good, flaky}
    assert client.status().unreadable_items == 0

    caplog.set_level("DEBUG")
    with pytest.raises(VaultwardenCryptoError):
        await client.resolve(flaky, "password")
    logged = " ".join(record.getMessage() + repr(vars(record)) for record in caplog.records)
    assert "became unreadable" in logged
    assert flaky not in logged and good not in logged

    assert [item.item_id for item in await client.list_items()] == [good]
    assert client.status().unreadable_items == 1
    with pytest.raises(VaultwardenCryptoError):
        await client.resolve(flaky, "username")
    assert await client.resolve(good, "password") == "good-pw"


async def test_failed_unlock_leaves_a_clean_locked_client_that_can_retry(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    server.add(server.item_key_cipher(login={"password": "x"}))
    server.sync_ciphers = "not-a-list"
    client = make_client()

    with pytest.raises(VaultwardenProtocolError):
        await client.unlock()
    assert not client.is_unlocked
    assert not any(isinstance(value, bytes) for value in vars(client).values())
    assert client._snapshot is None and client._wrapped_keys is None
    with pytest.raises(VaultwardenLockedError):
        await client.list_items()

    server.sync_ciphers = None
    await client.unlock()
    assert client.is_unlocked


async def test_private_key_is_validated_before_the_sync_is_requested(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    server.wrapped_private_key = enc_string(server.user_key, b"not a pkcs8 der key")
    client = make_client()

    with pytest.raises(VaultwardenCryptoError):
        await client.unlock()
    assert server.sync_calls == 0
    assert not client.is_unlocked


async def test_changed_account_keys_on_token_renewal_lock_the_client(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "x"}))
    client = await unlocked(make_client)
    server.token_user_key = enc_string(stretch(os.urandom(32)), os.urandom(64))
    server.revision += 1

    with pytest.raises(VaultwardenKeysChangedError):
        await client.ensure_fresh(timedelta(hours=24))
    assert not client.is_unlocked
    with pytest.raises(VaultwardenLockedError):
        await client.resolve(item_id, "password")
    with pytest.raises(VaultwardenLockedError, match="new client"):
        await client.unlock()


async def test_readers_see_the_complete_old_or_new_snapshot_during_a_resync(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    old_id = server.add(server.item_key_cipher(name="Old", login={"password": "old-pw"}))
    client = await unlocked(make_client)
    server.ciphers.clear()
    new_cipher = {
        **server.item_key_cipher(name="New", login={"password": "new-pw"}),
        "id": "00000000-0000-4000-8000-0000000000ee",
    }
    new_id = server.add(new_cipher)
    server.sync_gate = asyncio.Event()
    refresh = asyncio.create_task(client.ensure_fresh(timedelta(hours=24)))
    await asyncio.wait_for(server.sync_entered.wait(), 5)

    # the re-sync is paused inside /api/sync: readers still see only the old snapshot
    assert [item.item_id for item in await client.list_items()] == [old_id]
    assert await client.resolve(old_id, "password") == "old-pw"
    with pytest.raises(VaultwardenItemNotFoundError):
        await client.resolve(new_id, "password")

    server.sync_gate.set()
    await refresh
    assert [item.item_id for item in await client.list_items()] == [new_id]
    assert await client.resolve(new_id, "password") == "new-pw"
    with pytest.raises(VaultwardenItemNotFoundError):
        await client.resolve(old_id, "password")


def _enc_with_lengths(iv: int, mac: int, ciphertext: int) -> str:
    """A syntactically valid EncString type 2 with arbitrary part sizes."""
    return f"2.{b64(bytes(iv))}|{b64(bytes(ciphertext))}|{b64(bytes(mac))}"


def _exception_chain(error: BaseException) -> list[BaseException]:
    seen: list[BaseException] = []
    pending: list[BaseException | None] = [error]
    while pending:
        current = pending.pop()
        if current is None or any(current is known for known in seen):
            continue
        seen.append(current)
        pending.extend([current.__cause__, current.__context__])
    return seen


def _assert_clean_chain(error: BaseException) -> None:
    for link in _exception_chain(error):
        assert not isinstance(link, httpx.HTTPError | httpx.InvalidURL), type(link)
        assert not type(link).__module__.startswith(("httpx", "httpcore")), type(link)
        assert CLIENT_SECRET not in repr(link)
        assert CLIENT_SECRET not in "".join(map(str, link.args))
        assert MASTER_PASSWORD not in repr(link)


async def test_exception_chains_contain_no_httpx_exception_or_secret(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": PASSWORD_PLAINTEXT}))
    errors: list[BaseException] = []

    def network(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url} {CLIENT_SECRET}", request=request)

    def invalid_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=f"not json {CLIENT_SECRET}")

    for handler in (network, invalid_json):
        client = make_client(http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        with pytest.raises(VaultwardenError) as excinfo:
            await client.unlock()
        errors.append(excinfo.value)

    # a timeout on a later call, an auth failure and a failed retry after a 401
    client = await unlocked(make_client)
    server.revision += 1
    server.api_queue = ["timeout"]
    await client.ensure_fresh(timedelta(hours=24))  # stale, no exception to inspect
    server.api_queue = ["401", "timeout"]
    with pytest.raises(VaultwardenAuthError) as excinfo:
        await client.ensure_fresh(timedelta(hours=24))
    errors.append(excinfo.value)
    with pytest.raises(VaultwardenAuthError) as excinfo:
        await client.resolve(item_id, "password")
    errors.append(excinfo.value)
    bad_secret = make_client(client_secret="wrong-" + CLIENT_SECRET)
    with pytest.raises(VaultwardenAuthError) as excinfo:
        await bad_secret.unlock()
    errors.append(excinfo.value)

    # parse and crypto failures of values
    server.api_queue = []
    cipher = server.item_key_cipher(login={"password": PASSWORD_PLAINTEXT})
    prefix, _, body = cipher["login"]["password"].partition(".")
    cipher["login"]["password"] = f"{prefix}.{body.split('|')[0]}|AAAA|{b64(bytes(32))}"
    cipher["revisionDate"] = "not a date"
    broken = server.add(cipher)
    fresh = await unlocked(make_client)
    assert fresh.status().unreadable_items == 1
    with pytest.raises(VaultwardenCryptoError) as excinfo:
        await fresh.resolve(broken, "password")
    errors.append(excinfo.value)
    for bad_value in ("not-base64!.x", "2.!!!|!!!|!!!", "2.AAAA|AAAA|AAAA", "9.AAAA"):
        with pytest.raises(VaultwardenError) as excinfo:
            vaultwarden_module.decrypt_enc_string(bad_value, os.urandom(64))
        errors.append(excinfo.value)
    with pytest.raises(VaultwardenConfigurationError) as excinfo:
        make_client(endpoints=_endpoints("https://[invalid"))
    errors.append(excinfo.value)

    assert len(errors) >= 8
    for error in errors:
        _assert_clean_chain(error)


@pytest.mark.parametrize("field_type", [[0], {"a": 1}, "0", None, 1.5, True, [1, 2], {"x": [1]}])
async def test_custom_field_with_a_non_integer_type_is_isolated(
    server: FakeServer, make_client: Callable[..., VaultwardenClient], field_type: Any
) -> None:
    good = server.add(server.item_key_cipher(name="Good", login={"password": "good-pw"}))
    bad_cipher = server.item_key_cipher(name="Bad", fields=[("f", "v", 0)])
    bad_cipher["fields"][0]["type"] = field_type
    bad = server.add(bad_cipher)
    client = await unlocked(make_client)

    assert [item.item_id for item in await client.list_items()] == [good]
    assert client.status().unreadable_items == 1
    with pytest.raises(VaultwardenCryptoError):
        await client.resolve(bad, "fields.f")


@pytest.mark.parametrize(
    "prefix",
    ["²", "٢", "２", "2\u00b2", "²2", "1" * 5000, "-2", "+2", " 2", "2 ", "", "x"],
    ids=lambda value: f"len{len(value)}-{ascii(value)[:12]}",
)
async def test_non_ascii_or_oversized_enc_string_prefix_is_isolated(
    server: FakeServer, make_client: Callable[..., VaultwardenClient], prefix: str
) -> None:
    good = server.add(server.item_key_cipher(name="Good", login={"password": "good-pw"}))
    bad_cipher = server.item_key_cipher(name="Bad")
    bad_cipher["name"] = prefix + "." + bad_cipher["name"].partition(".")[2]
    bad = server.add(bad_cipher)
    client = await unlocked(make_client)

    assert [item.item_id for item in await client.list_items()] == [good]
    assert client.status().unreadable_items == 1
    with pytest.raises(VaultwardenCryptoError):
        await client.resolve(bad, "notes")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda body: body.pop("Key"),
        lambda body: body.pop("PrivateKey"),
        lambda body: body.pop("access_token"),
        lambda body: body.pop("expires_in"),
        lambda body: body.__setitem__("Key", None),
        lambda body: body.__setitem__("Key", 7),
        lambda body: body.__setitem__("Key", "not an enc string"),
        lambda body: body.__setitem__("Key", "4." + b64(b"rsa")),
        lambda body: body.__setitem__("PrivateKey", "2.AAAA|AAAA"),
        lambda body: body.__setitem__("expires_in", "soon"),
        # ciphertext lengths: IV 15 B, MAC 31 B, empty and non-multiple-of-16 ciphertext
        lambda body: body.__setitem__("Key", _enc_with_lengths(15, 32, 32)),
        lambda body: body.__setitem__("Key", _enc_with_lengths(16, 31, 32)),
        lambda body: body.__setitem__("Key", _enc_with_lengths(16, 32, 0)),
        lambda body: body.__setitem__("Key", _enc_with_lengths(16, 32, 17)),
        # the user key ciphertext is exactly 80 B (64 B key + PKCS7 padding)
        lambda body: body.__setitem__("Key", _enc_with_lengths(16, 32, 16)),
        lambda body: body.__setitem__("Key", _enc_with_lengths(16, 32, 64)),
        lambda body: body.__setitem__("Key", _enc_with_lengths(16, 32, 96)),
        lambda body: body.__setitem__("PrivateKey", _enc_with_lengths(16, 32, 31)),
        # bearer fields
        lambda body: body.__setitem__("access_token", "tökén-ünïcode"),
        lambda body: body.__setitem__("access_token", "has space"),
        lambda body: body.__setitem__("access_token", "line\nbreak"),
        lambda body: body.__setitem__("access_token", "ctl\x00char"),
        lambda body: body.__setitem__("access_token", ""),
        lambda body: body.__setitem__("access_token", "a" * 8193),
        lambda body: body.__setitem__("expires_in", 10**12),
        lambda body: body.__setitem__("expires_in", 30 * 24 * 3600 + 1),
        lambda body: body.__setitem__("expires_in", 0),
        lambda body: body.__setitem__("expires_in", -5),
        lambda body: body.__setitem__("expires_in", True),
        lambda body: body.__setitem__("expires_in", 7200.5),
    ],
)
async def test_malformed_token_renewal_is_a_failed_resync_not_a_key_change(
    server: FakeServer,
    make_client: Callable[..., VaultwardenClient],
    monkeypatch: pytest.MonkeyPatch,
    mutate: Callable[[dict[str, Any]], Any],
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "cached-password"}))
    clock = [1000.0]
    monkeypatch.setattr(
        vaultwarden_module, "time", types.SimpleNamespace(monotonic=lambda: clock[0])
    )
    client = await unlocked(make_client)
    verified_at = client.status().verified_at
    published = (client._access_token, client._token_expires_monotonic)
    server.revision += 1  # forces a token renewal before the re-sync

    def malformed(body: dict[str, Any]) -> dict[str, Any]:
        mutate(body)
        return body

    server.token_mutator = malformed
    max_stale = timedelta(hours=24)

    clock[0] += 3600
    status = await client.ensure_fresh(max_stale)
    assert status.stale
    assert status.verified_at == verified_at
    assert client.is_unlocked
    # a rejected token response publishes neither the token nor its deadline
    assert (client._access_token, client._token_expires_monotonic) == published
    assert await client.resolve(item_id, "password") == "cached-password"

    clock[0] += 24 * 3600
    with pytest.raises(VaultwardenSnapshotExpiredError):
        await client.ensure_fresh(max_stale)
    with pytest.raises(VaultwardenSnapshotExpiredError):
        await client.resolve(item_id, "password")
    assert client.is_unlocked  # expired, but not a key change: no lock-out


async def test_valid_but_different_account_keys_lock_the_client(
    server: FakeServer, make_client: Callable[..., VaultwardenClient]
) -> None:
    item_id = server.add(server.item_key_cipher(login={"password": "x"}))
    client = await unlocked(make_client)
    server.revision += 1
    server.token_mutator = lambda body: {
        **body,
        "PrivateKey": enc_string(os.urandom(64), os.urandom(300)),
    }

    with pytest.raises(VaultwardenKeysChangedError):
        await client.ensure_fresh(timedelta(hours=24))
    assert not client.is_unlocked
    with pytest.raises(VaultwardenLockedError):
        await client.resolve(item_id, "password")


def test_all_errors_share_one_base_class() -> None:
    for error in (
        VaultwardenAmbiguousFieldError,
        VaultwardenAuthError,
        VaultwardenCryptoError,
        VaultwardenFieldNotFoundError,
        VaultwardenConfigurationError,
        VaultwardenFieldNotPermittedError,
        VaultwardenItemNotFoundError,
        VaultwardenKeysChangedError,
        VaultwardenLockedError,
        VaultwardenProtocolError,
        VaultwardenSnapshotExpiredError,
        VaultwardenTotpError,
        VaultwardenUnavailableError,
        VaultwardenUnsupportedEncStringError,
    ):
        assert issubclass(error, VaultwardenError)


async def test_a_closed_client_publishes_nothing_from_an_unlock_or_refresh_in_flight(
    make_client: Callable[..., VaultwardenClient], server: FakeServer
) -> None:
    server.add(server.item_key_cipher(login={"password": "closed-client-secret"}))
    server.sync_gate = asyncio.Event()
    unlocking = make_client()
    unlock = asyncio.ensure_future(unlocking.unlock())
    await asyncio.wait_for(server.sync_entered.wait(), 10)
    await unlocking.aclose()
    server.sync_gate.set()
    with pytest.raises(VaultwardenLockedError):
        await unlock
    assert unlocking._snapshot is None and unlocking._access_token is None
    with pytest.raises(VaultwardenLockedError):
        await unlocking.unlock()

    server.sync_gate = None
    refreshing = await unlocked(make_client)
    server.revision += 1
    server.sync_entered.clear()
    server.sync_gate = asyncio.Event()
    refresh = asyncio.ensure_future(refreshing.ensure_fresh(timedelta(hours=24)))
    await asyncio.wait_for(server.sync_entered.wait(), 10)
    await refreshing.aclose()
    server.sync_gate.set()
    with pytest.raises(VaultwardenLockedError):
        await refresh
    assert refreshing._snapshot is None and refreshing._access_token is None
    with pytest.raises(VaultwardenLockedError):
        await refreshing.list_items()
    with pytest.raises(VaultwardenLockedError):
        refreshing.status()


async def test_reads_refuse_a_snapshot_past_the_clients_own_max_stale(
    make_client: Callable[..., VaultwardenClient], server: FakeServer
) -> None:
    from cognis.providers.credentials.vaultwarden import VaultwardenSnapshotExpiredError

    item_id = server.add(server.item_key_cipher(login={"password": "x"}))
    client = await unlocked(make_client, max_stale=timedelta(0))
    await asyncio.sleep(0.01)

    for read in (client.list_items, client.status, lambda: client.get_item(item_id)):
        with pytest.raises(VaultwardenSnapshotExpiredError):
            result = read()
            if asyncio.iscoroutine(result):
                await result
