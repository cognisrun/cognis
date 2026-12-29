"""Contract test: the Vaultwarden client against a real Vaultwarden container.

Opt-in: skipped unless Docker and the official ``bw`` CLI are available. ``bw`` is the
independent oracle (never a runtime dependency): it validates the fixture's account and
organization cryptography, creates every item with the official encryption, and provides
the expected TOTP codes and the set of items the service account may see.

Vaultwarden runs with a throwaway self-signed certificate because ``bw`` refuses plain
HTTP even for localhost. The outage test stops its own private container.

Coverage is mixed-layer. The client tests drive ``VaultwardenClient`` directly. The product
test creates the account credential, the connection, its tests and the approved link over the
REST API of an application with a SQLite database, then resolves through the provider's
``resolve_ref`` (what ``ToolRouter`` calls) and reads the 1107 event from the organization
log; it does not run an agent turn.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from cognis.providers.credentials.vaultwarden import (
    VaultwardenAuthError,
    VaultwardenClient,
    VaultwardenCryptoError,
    VaultwardenFieldNotFoundError,
    VaultwardenFieldNotPermittedError,
    VaultwardenItem,
    VaultwardenSnapshotExpiredError,
)
from cognis.providers.credentials.vaultwarden_servers import endpoints_for
from tests.contract.vaultwarden_support import (
    Account,
    Org,
    VaultwardenAdmin,
    write_self_signed_certificate,
)

IMAGE = (
    "vaultwarden/server:1.38.0@sha256:"
    "56a42f2a8c00a9cdc4ba9e4bcbbe752799d2fa602544b380aa487ca1013ff950"
)
BW_BINARY = os.environ.get("COGNIS_TEST_BW") or shutil.which("bw")

if shutil.which("docker") is None:
    pytest.skip("docker is not installed", allow_module_level=True)
if subprocess.run(["docker", "info"], capture_output=True, check=False).returncode != 0:
    pytest.skip("the Docker daemon is not reachable", allow_module_level=True)
if BW_BINARY is None:
    pytest.skip(
        "the Bitwarden CLI (bw) is not on PATH; set COGNIS_TEST_BW to its path",
        allow_module_level=True,
    )

if subprocess.run([BW_BINARY, "--version"], capture_output=True, check=False).returncode != 0:
    pytest.skip("the Bitwarden CLI cannot run (it needs Node.js >= 22)", allow_module_level=True)

OWNER_PASSWORD = "owner-master-password-1"
COGNIS_PASSWORD = "cognis-master-password-2"
ARGON_PASSWORD = "argon-master-password-3"
TOTP_SECRET = "JBSWY3DPEHPK3PXP"
TOTP_URI = (
    f"otpauth://totp/Example:alice@example.org?secret={TOTP_SECRET}"
    "&issuer=Example&digits=8&period=60"
)
UNICODE_PASSWORD = "pässwörd-✓-1"
RESTRICTED = "No passwords"  # granted as "Can view, except passwords"


@dataclass
class Expected:
    """An item as the fixture created it: id and the plaintext of every client field."""

    item_id: str
    name: str
    fields: dict[str, str]
    uris: tuple[str, ...] = ()


@dataclass
class Stack:
    base_url: str
    cert_path: Path
    owner: Account
    cognis: Account
    argon: Account
    org: Org
    shared: dict[str, Expected] = field(default_factory=dict)
    restricted: Expected | None = None
    private_item_id: str = ""
    personal_item_id: str = ""
    trashed_item_id: str = ""
    argon_item: Expected | None = None
    owner_bw: Bw | None = None
    cognis_api_bw: Bw | None = None


class Bw:
    """The official Bitwarden CLI with its own isolated data directory."""

    def __init__(self, appdata: Path, base_url: str, cert_path: Path) -> None:
        assert BW_BINARY is not None
        self.appdata = appdata
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("BW_", "BITWARDENCLI_", "NODE_"))
        }
        self.env.update(
            BITWARDENCLI_APPDATA_DIR=str(appdata),
            BW_NOINTERACTION="true",
            NODE_NO_WARNINGS="1",
            NODE_EXTRA_CA_CERTS=str(cert_path),
        )
        self.run("config", "server", base_url)

    def run(self, *args: str, extra_env: dict[str, str] | None = None) -> str:
        assert BW_BINARY is not None
        completed = subprocess.run(
            [BW_BINARY, *args],
            env={**self.env, **(extra_env or {})},
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        assert completed.returncode == 0, f"bw {args[0]} {args[1] if len(args) > 1 else ''} failed"
        return completed.stdout

    def json(self, *args: str) -> Any:
        return json.loads(self.run(*args))

    def login(self, email: str, password: str) -> None:
        session = self.run(
            "login",
            email,
            "--passwordenv",
            "BW_PASSWORD",
            "--raw",
            extra_env={"BW_PASSWORD": password},
        ).strip()
        assert session
        self.env["BW_SESSION"] = session

    def login_with_api_key(self, client_id: str, client_secret: str, password: str) -> None:
        self.run(
            "login",
            "--apikey",
            extra_env={"BW_CLIENTID": client_id, "BW_CLIENTSECRET": client_secret},
        )
        self.unlock(password)

    def unlock(self, password: str) -> None:
        session = self.run(
            "unlock", "--passwordenv", "BW_PASSWORD", "--raw", extra_env={"BW_PASSWORD": password}
        ).strip()
        assert session
        self.env["BW_SESSION"] = session

    def create_item(self, item: dict[str, Any]) -> str:
        encoded = base64.b64encode(json.dumps(item).encode()).decode()
        created = json.loads(self.run("create", "item", encoded))
        return str(created["id"])

    def edit_item(self, item_id: str, item: dict[str, Any]) -> None:
        encoded = base64.b64encode(json.dumps(item).encode()).decode()
        self.run("edit", "item", item_id, encoded)


def _login_item(
    name: str,
    *,
    org_id: str | None = None,
    collection: str | None = None,
    username: str | None = None,
    password: str | None = None,
    uri: str | None = None,
    totp: str | None = None,
    notes: str | None = None,
    fields: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "organizationId": org_id,
        "collectionIds": [collection] if collection else [],
        "folderId": None,
        "type": 1,
        "name": name,
        "notes": notes,
        "favorite": False,
        "fields": fields or [],
        "login": {
            "uris": [{"match": None, "uri": uri}] if uri else [],
            "username": username,
            "password": password,
            "totp": totp,
        },
        "secureNote": None,
        "card": None,
        "identity": None,
    }


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _wait_until_alive(base_url: str, cert_path: Path) -> None:
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        with contextlib.suppress(httpx.HTTPError):
            if httpx.get(f"{base_url}/alive", verify=str(cert_path), timeout=2).status_code == 200:
                return
        time.sleep(0.5)
    raise AssertionError("Vaultwarden did not become ready")


def _ssh_key_pair() -> tuple[str, str]:
    key = ed25519.Ed25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    ).decode()
    public = (
        key.public_key()
        .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
        .decode()
    )
    return private, public


def _remove_container(name: str) -> None:
    """Remove the container; only "No such container" (already gone via --rm) is tolerated."""
    removed = subprocess.run(
        ["docker", "rm", "-f", name], capture_output=True, text=True, check=False
    )
    if removed.returncode != 0 and "No such container" not in removed.stderr:
        raise RuntimeError(f"docker rm -f {name} failed: {removed.stderr.strip()[-300:]}")


@dataclass
class Container:
    workdir: Path
    base_url: str
    cert_path: Path
    name: str


def _start_container(cleanup: contextlib.ExitStack) -> Container:
    """Start a throwaway Vaultwarden; ``cleanup`` removes it and the temp dir, also on failure."""
    name = f"cognis-vw-contract-{uuid.uuid4().hex[:8]}"
    workdir = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix="cognis-vw-")))
    cleanup.callback(_remove_container, name)
    tls_dir = workdir / "tls"
    tls_dir.mkdir()
    cert_path, _ = write_self_signed_certificate(tls_dir)
    port = _free_port()
    base_url = f"https://127.0.0.1:{port}"
    started = subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--rm",
            "--name",
            name,
            "-p",
            f"127.0.0.1:{port}:80",
            "-v",
            f"{tls_dir}:/ssl:ro",
            "-e",
            'ROCKET_TLS={certs="/ssl/cert.pem",key="/ssl/key.pem"}',
            "-e",
            "SIGNUPS_ALLOWED=true",
            # Organization events are off by default; the viewed-event test reads the log.
            "-e",
            "ORG_EVENTS_ENABLED=true",
            "-e",
            f"DOMAIN={base_url}",
            # The image refuses to start without a volume unless this is acknowledged.
            "-e",
            "I_REALLY_WANT_VOLATILE_STORAGE=true",
            # Every test unlocks a client; the default burst of 10 logins/min returns 429.
            "-e",
            "LOGIN_RATELIMIT_MAX_BURST=1000",
            IMAGE,
        ],  # fmt: skip
        capture_output=True,
        text=True,
        check=False,
    )
    assert started.returncode == 0, started.stderr[-500:]
    _wait_until_alive(base_url, cert_path)
    return Container(workdir, base_url, cert_path, name)


@pytest.fixture(scope="module")
def stack() -> Iterator[Stack]:
    with contextlib.ExitStack() as cleanup:
        container = _start_container(cleanup)
        yield _build_stack(cleanup, container)


@dataclass
class OutageStack:
    container: Container
    account: Account
    item_id: str


@pytest.fixture
def outage_stack() -> Iterator[OutageStack]:
    """A private container with one account and item, so the test may stop it."""
    with contextlib.ExitStack() as cleanup:
        container = _start_container(cleanup)
        admin = VaultwardenAdmin(container.base_url, str(container.cert_path))
        cleanup.callback(admin.close)
        account = Account("outage@example.org", COGNIS_PASSWORD, kdf=0)
        admin.register(account)
        admin.login(account)
        admin.issue_api_key(account)
        item_id = admin.create_personal_login(
            account, name="Outage item", username="ivan", password=UNICODE_PASSWORD
        )
        yield OutageStack(container, account, item_id)


def _build_stack(cleanup: contextlib.ExitStack, container: Container) -> Stack:
    workdir, base_url, cert_path = container.workdir, container.base_url, container.cert_path
    admin = VaultwardenAdmin(base_url, str(cert_path))
    cleanup.callback(admin.close)
    owner = Account("owner@example.org", OWNER_PASSWORD, kdf=0)
    cognis = Account("cognis@example.org", COGNIS_PASSWORD, kdf=0)
    argon = Account("argon@example.org", ARGON_PASSWORD, kdf=1)

    def new_bw(name: str) -> Bw:
        appdata = workdir / name
        appdata.mkdir()
        return Bw(appdata, base_url, cert_path)

    # 1. Accounts registered with fixture crypto, then accepted by the official CLI.
    for account in (owner, cognis, argon):
        admin.register(account)
        admin.login(account)
    owner_bw = new_bw("bw-owner")
    owner_bw.login(owner.email, owner.password)
    owner_bw.unlock(owner.password)
    cognis_bw = new_bw("bw-cognis-password")
    cognis_bw.login(cognis.email, cognis.password)
    cognis_bw.unlock(cognis.password)
    argon_bw = new_bw("bw-argon")
    argon_bw.login(argon.email, argon.password)
    argon_bw.unlock(argon.password)

    # 2. Organization with two collections, cross-checked with bw.
    org = admin.create_organization(owner, "Contract Org", ["Shared", "Private", RESTRICTED])
    owner_bw.run("sync")
    organizations = owner_bw.json("list", "organizations")
    assert [(entry["id"], entry["name"]) for entry in organizations] == [(org.id, "Contract Org")]
    collections = {
        entry["name"]: entry["id"]
        for entry in owner_bw.json("list", "org-collections", "--organizationid", org.id)
    }
    assert collections["Shared"] == org.collections["Shared"]
    assert collections["Private"] == org.collections["Private"]

    # 3. cognis becomes a confirmed member with "Can view" on Shared only.
    admin.add_confirmed_member(
        owner, org, cognis, ["Shared", RESTRICTED], hide_passwords_in=(RESTRICTED,)
    )
    members = owner_bw.json("list", "org-members", "--organizationid", org.id)
    member = next(entry for entry in members if entry["email"] == cognis.email)
    assert member["status"] == 2  # Confirmed
    admin.issue_api_key(cognis)

    # 4. Items, created with the official client encryption.
    shared = org.collections["Shared"]
    expected: dict[str, Expected] = {}

    login_id = owner_bw.create_item(
        _login_item(
            "Login with TOTP",
            org_id=org.id,
            collection=shared,
            username="alice@example.org",
            password="correct horse battery staple",
            uri="https://example.org/login",
            totp=TOTP_URI,
            notes="login notes\nsecond line",
        )
    )
    expected["totp"] = Expected(
        login_id,
        "Login with TOTP",
        {
            "username": "alice@example.org",
            "password": "correct horse battery staple",
            "notes": "login notes\nsecond line",
        },
        ("https://example.org/login",),
    )
    note_id = owner_bw.create_item(
        {
            "organizationId": org.id,
            "collectionIds": [shared],
            "folderId": None,
            "type": 2,
            "name": "Secure note",
            "notes": "the note body",
            "favorite": False,
            "fields": [],
            "login": None,
            "secureNote": {"type": 0},
            "card": None,
            "identity": None,
        }
    )
    expected["note"] = Expected(note_id, "Secure note", {"notes": "the note body"})
    custom_id = owner_bw.create_item(
        _login_item(
            "Custom fields",
            org_id=org.id,
            collection=shared,
            username="bob",
            password=UNICODE_PASSWORD,
            fields=[
                {"name": "API token", "value": "tok-0123456789", "type": 0},
                {"name": "Hidden pin", "value": "pin 4711", "type": 1},
            ],
        )
    )
    expected["custom"] = Expected(
        custom_id,
        "Custom fields",
        {
            "username": "bob",
            "password": UNICODE_PASSWORD,
            "fields.API token": "tok-0123456789",
            "fields.Hidden pin": "pin 4711",
        },
    )
    private_key, public_key = _ssh_key_pair()
    ssh_id = owner_bw.create_item(
        {
            "organizationId": org.id,
            "collectionIds": [shared],
            "folderId": None,
            "type": 5,
            "name": "SSH key",
            "notes": None,
            "favorite": False,
            "fields": [],
            "login": None,
            "secureNote": None,
            "card": None,
            "identity": None,
            "sshKey": {"privateKey": private_key, "publicKey": public_key, "keyFingerprint": "x"},
        }
    )
    expected["ssh"] = Expected(
        ssh_id, "SSH key", {"private_key": private_key, "public_key": public_key}
    )
    editable_id = owner_bw.create_item(
        _login_item(
            "Editable",
            org_id=org.id,
            collection=shared,
            username="carol",
            password="before-edit",
        )
    )
    expected["editable"] = Expected(
        editable_id, "Editable", {"username": "carol", "password": "before-edit"}
    )
    # Created through the API without a per-item key to cover the org-key-only path.
    legacy_id = admin.create_org_login_without_item_key(
        owner, org, "Shared", name="Without item key", username="dave", password="org-key-only"
    )
    expected["legacy"] = Expected(
        legacy_id, "Without item key", {"username": "dave", "password": "org-key-only"}
    )
    restricted_id = owner_bw.create_item(
        _login_item(
            "Restricted login",
            org_id=org.id,
            collection=org.collections[RESTRICTED],
            username="judy",
            password="hidden-from-cognis",
            totp=TOTP_URI,
        )
    )
    trashed_id = owner_bw.create_item(
        _login_item(
            "Trashed", org_id=org.id, collection=shared, username="eve", password="in-the-trash"
        )
    )
    owner_bw.run("delete", "item", trashed_id)
    private_id = owner_bw.create_item(
        _login_item(
            "Private login",
            org_id=org.id,
            collection=org.collections["Private"],
            username="frank",
            password="private-only",
        )
    )
    personal_id = owner_bw.create_item(
        _login_item("Owner personal", username="grace", password="personal-only")
    )
    argon_id = argon_bw.create_item(
        _login_item("Argon personal", username="heidi", password="argon-personal-secret")
    )
    admin.issue_api_key(argon)

    # 5. 2FA on the service account: API key login must keep working.
    admin.enable_authenticator_2fa(cognis)
    cognis_api_bw = new_bw("bw-cognis-api")
    cognis_api_bw.login_with_api_key(
        cognis.api_client_id, cognis.api_client_secret, cognis.password
    )
    cognis_api_bw.run("sync")

    return Stack(
        base_url=base_url,
        cert_path=cert_path,
        owner=owner,
        cognis=cognis,
        argon=argon,
        org=org,
        shared=expected,
        restricted=Expected(restricted_id, "Restricted login", {"username": "judy"}),
        private_item_id=private_id,
        personal_item_id=personal_id,
        trashed_item_id=trashed_id,
        argon_item=Expected(
            argon_id, "Argon personal", {"username": "heidi", "password": "argon-personal-secret"}
        ),
        cognis_api_bw=cognis_api_bw,
        owner_bw=owner_bw,
    )


def _make_client(
    stack: Stack | Container,
    account: Account,
    password: str,
    http_client: httpx.AsyncClient,
    **overrides: str,
) -> VaultwardenClient:
    arguments: dict[str, Any] = {
        "endpoints": endpoints_for("custom", stack.base_url),
        "email": account.email,
        "client_id": account.api_client_id,
        "client_secret": account.api_client_secret,
        "master_password": password,
        "device_identifier": "5d3f0b0e-6f5c-4f0e-9d58-2a7c2f6f9a11",
        "device_name": "cognis-contract-test",
        "http_client": http_client,
    }
    return VaultwardenClient(**{**arguments, **overrides})


@pytest_asyncio.fixture
async def http_client(stack: Stack) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(verify=str(stack.cert_path), timeout=30) as client:
        yield client


@pytest_asyncio.fixture
async def client(stack: Stack, http_client: httpx.AsyncClient) -> VaultwardenClient:
    unlocked = _make_client(stack, stack.cognis, COGNIS_PASSWORD, http_client)
    await unlocked.unlock()
    return unlocked


def _by_id(items: list[VaultwardenItem]) -> dict[str, VaultwardenItem]:
    return {item.item_id: item for item in items}


def test_official_cli_accepts_the_fixture_accounts_and_organization(stack: Stack) -> None:
    # The fixture asserts bw login/unlock for all three accounts (PBKDF2 and Argon2id),
    # `bw list organizations`, `bw list org-collections` and the confirmed membership
    # while building the stack; reaching this point means the oracle accepted them.
    assert stack.argon.kdf == 1 and stack.cognis.kdf == 0
    assert stack.cognis_api_bw is not None


async def test_client_sees_exactly_the_shared_items(
    stack: Stack, client: VaultwardenClient
) -> None:
    items = await client.list_items()

    assert stack.restricted is not None
    # "Shared" plus the collection granted as "Can view, except passwords".
    shared_ids = {entry.item_id for entry in stack.shared.values()} | {stack.restricted.item_id}
    assert {item.item_id for item in items} == shared_ids
    forbidden = {stack.private_item_id, stack.personal_item_id, stack.trashed_item_id}
    assert not forbidden & {item.item_id for item in items}
    # The official CLI, logged in as the same account with its API key, sees the same set.
    assert stack.cognis_api_bw is not None
    oracle_ids = {entry["id"] for entry in stack.cognis_api_bw.json("list", "items")}
    assert oracle_ids == shared_ids
    assert client.status().unreadable_items == 0
    assert all(item.organization_id == stack.org.id for item in items)
    assert {item.collection_ids for item in items} == {
        (stack.org.collections["Shared"],),
        (stack.org.collections[RESTRICTED],),
    }


async def test_collection_names_are_decrypted_with_the_organization_key(
    stack: Stack, client: VaultwardenClient
) -> None:
    collections = await client.list_collections()

    # The account sees "Shared" and the "Can view, except passwords" collection, by name.
    assert {item.name: item.collection_id for item in collections} == {
        "Shared": stack.org.collections["Shared"],
        RESTRICTED: stack.org.collections[RESTRICTED],
    }
    assert {item.organization_id for item in collections} == {stack.org.id}
    # The official CLI, logged in as the same account, decrypts the same names.
    assert stack.cognis_api_bw is not None
    oracle = {
        entry["id"]: entry["name"] for entry in stack.cognis_api_bw.json("list", "collections")
    }
    assert {item.collection_id: item.name for item in collections} == oracle
    assert client.status().collection_count == len(collections)


async def test_list_items_has_metadata_and_no_values(
    stack: Stack, client: VaultwardenClient
) -> None:
    items = _by_id(await client.list_items())

    totp = items[stack.shared["totp"].item_id]
    assert (totp.name, totp.item_type) == ("Login with TOTP", "login")
    assert totp.field_names == ("notes", "otp", "password", "username")
    assert totp.uri_origins == ("https://example.org",)  # the path is not exposed
    assert totp.revision_date is not None
    assert items[stack.shared["note"].item_id].item_type == "secure_note"
    assert items[stack.shared["note"].item_id].field_names == ("notes",)
    assert items[stack.shared["ssh"].item_id].item_type == "ssh_key"
    assert items[stack.shared["ssh"].item_id].field_names == ("private_key", "public_key")
    assert items[stack.shared["custom"].item_id].field_names == (
        "fields.API token",
        "fields.Hidden pin",
        "password",
        "username",
    )
    rendered = repr(list(items.values()))
    for entry in stack.shared.values():
        for value in entry.fields.values():
            assert value not in rendered
    assert TOTP_SECRET not in rendered


async def test_resolve_returns_the_exact_plaintext_given_to_bw(
    stack: Stack, client: VaultwardenClient
) -> None:
    for entry in stack.shared.values():
        for name, value in entry.fields.items():
            assert await client.resolve(entry.item_id, name) == value, (entry.name, name)
    with pytest.raises(VaultwardenFieldNotFoundError):
        await client.resolve(stack.shared["note"].item_id, "password")


async def test_can_view_except_passwords_hides_password_and_otp(
    stack: Stack, client: VaultwardenClient
) -> None:
    assert stack.restricted is not None
    item_id = stack.restricted.item_id
    item = _by_id(await client.list_items())[item_id]

    assert item.field_names == ("username",)
    assert await client.resolve(item_id, "username") == "judy"
    for field_name in ("password", "otp"):
        with pytest.raises(VaultwardenFieldNotPermittedError) as excinfo:
            await client.resolve(item_id, field_name)
        assert "hidden-from-cognis" not in str(excinfo.value)
    # The unrestricted Shared item with the same shape still resolves its password and otp.
    shared_totp = stack.shared["totp"].item_id
    assert "password" in _by_id(await client.list_items())[shared_totp].field_names
    assert await client.resolve(shared_totp, "otp")


async def test_otp_equals_bw_get_totp(stack: Stack, client: VaultwardenClient) -> None:
    owner_bw = stack.owner_bw
    assert owner_bw is not None
    item_id = stack.shared["totp"].item_id
    for _ in range(3):
        before = owner_bw.run("get", "totp", item_id).strip()
        code = await client.resolve(item_id, "otp")
        after = owner_bw.run("get", "totp", item_id).strip()
        if before == after:  # both reads fell into the same 60 s window
            assert len(code) == 8  # digits=8 from the otpauth URI, not the default 6
            assert code == before
            return
        time.sleep(60 - time.time() % 60 + 1)
    raise AssertionError("TOTP window kept changing between reads")


async def test_device_is_registered_as_linux_cli(
    stack: Stack, client: VaultwardenClient, http_client: httpx.AsyncClient
) -> None:
    # The client's own login (deviceType=25) must show up as a device of type "Linux CLI".
    token = await http_client.post(
        f"{stack.base_url}/identity/connect/token",
        headers={"Bitwarden-Client-Version": "2026.11.2"},
        data={
            "grant_type": "client_credentials",
            "scope": "api",
            "client_id": stack.cognis.api_client_id,
            "client_secret": stack.cognis.api_client_secret,
            "deviceType": "25",
            "deviceIdentifier": str(uuid.uuid4()),
            "deviceName": "contract-probe",
        },
    )
    assert token.status_code == 200
    devices = await http_client.get(
        f"{stack.base_url}/api/devices",
        headers={
            "Authorization": f"Bearer {token.json()['access_token']}",
            "Bitwarden-Client-Version": "2026.11.2",
        },
    )
    by_identifier = {device["identifier"]: device for device in devices.json()["data"]}
    registered = by_identifier["5d3f0b0e-6f5c-4f0e-9d58-2a7c2f6f9a11"]
    assert registered["type"] == 25
    assert registered["name"] == "cognis-contract-test"


async def test_wrong_credentials_are_typed_errors(
    stack: Stack, http_client: httpx.AsyncClient
) -> None:
    bad_secret = _make_client(
        stack, stack.cognis, COGNIS_PASSWORD, http_client, client_secret="not-the-api-key"
    )
    with pytest.raises(VaultwardenAuthError) as auth_error:
        await bad_secret.unlock()
    assert "not-the-api-key" not in str(auth_error.value)
    bad_password = _make_client(stack, stack.cognis, "not-the-master-password", http_client)
    with pytest.raises(VaultwardenCryptoError) as crypto_error:
        await bad_password.unlock()
    assert "not-the-master-password" not in str(crypto_error.value)


async def test_edit_through_bw_is_loaded_by_ensure_fresh(
    stack: Stack, client: VaultwardenClient
) -> None:
    owner_bw = stack.owner_bw
    assert owner_bw is not None
    entry = stack.shared["editable"]
    before = _by_id(await client.list_items())[entry.item_id]
    assert await client.resolve(entry.item_id, "password") == "before-edit"

    owner_bw.run("sync")
    item = owner_bw.json("get", "item", entry.item_id)
    item["login"]["password"] = "after-edit"
    owner_bw.edit_item(entry.item_id, item)

    status = await client.ensure_fresh(timedelta(hours=24))
    assert not status.stale
    assert await client.resolve(entry.item_id, "password") == "after-edit"
    after = _by_id(await client.list_items())[entry.item_id]
    assert before.revision_date is not None and after.revision_date is not None
    assert after.revision_date > before.revision_date
    entry.fields["password"] = "after-edit"


async def test_argon2id_account_unlocks(stack: Stack, http_client: httpx.AsyncClient) -> None:
    assert stack.argon_item is not None
    argon_client = _make_client(stack, stack.argon, ARGON_PASSWORD, http_client)
    await argon_client.unlock()

    items = await argon_client.list_items()
    assert [(item.item_id, item.organization_id) for item in items] == [
        (stack.argon_item.item_id, None)
    ]
    assert (
        await argon_client.resolve(stack.argon_item.item_id, "password")
        == (stack.argon_item.fields["password"])
    )


async def test_unreachable_server_serves_the_snapshot_only_within_max_stale(
    outage_stack: OutageStack,
) -> None:
    async with httpx.AsyncClient(verify=str(outage_stack.container.cert_path), timeout=30) as http:
        client = _make_client(
            outage_stack.container,
            outage_stack.account,
            COGNIS_PASSWORD,
            http,
        )
        await client.unlock()
        assert await client.resolve(outage_stack.item_id, "password") == UNICODE_PASSWORD
        subprocess.run(
            ["docker", "stop", "-t", "2", outage_stack.container.name],
            capture_output=True,
            check=True,
        )

        status = await client.ensure_fresh(timedelta(hours=24))
        assert status.stale
        assert await client.resolve(outage_stack.item_id, "password") == UNICODE_PASSWORD

        with pytest.raises(VaultwardenSnapshotExpiredError):
            await client.ensure_fresh(timedelta(0))


def test_a_user_connection_tests_links_resolves_and_reports_through_the_api(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Account credential, connection, test, approved link, resolve and the 1107 event.

    Mixed-layer coverage against the real server: the account credential, the connection,
    its tests (counts compared with the official CLI) and the link approval go through the
    REST API; the resolve goes through the provider's ``resolve_ref`` (the function
    ``ToolRouter`` calls), not through an agent turn.
    """

    from fastapi.testclient import TestClient

    from cognis.api.app import create_app
    from cognis.store.queries import create_agent, create_user

    email = "alice@example.org"
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    # The self-signed certificate comes in through SSL_CERT_FILE, which httpx honors.
    monkeypatch.setenv("SSL_CERT_FILE", str(stack.cert_path))
    entry = stack.shared["custom"]
    assert stack.cognis_api_bw is not None
    oracle_items = stack.cognis_api_bw.json("list", "items")
    oracle_collections = stack.cognis_api_bw.json("list", "collections")
    assert oracle_items and oracle_collections

    with TestClient(create_app()) as app_client:

        async def seed() -> None:
            async with app_client.app.state.session_factory() as session:  # type: ignore[attr-defined]
                await create_user(
                    session,
                    email=email,
                    name="Alice",
                    password_hash=app_client.app.state.password_hasher.hash("password123"),  # type: ignore[attr-defined]
                    role="user",
                )
                await create_agent(session, agent_id="a1", owner_email=email, name="a1")
                await session.commit()

        app_client.portal.call(seed)  # type: ignore[union-attr]
        token = app_client.app.state.auth_provider.sign_access_token(email, "Alice", "user")  # type: ignore[attr-defined]
        headers = {"Authorization": f"Bearer {token}"}
        api = "/api/v1"

        created = app_client.post(
            f"{api}/credentials",
            headers=headers,
            json={
                "credential_id": "vault-account",
                "kind": "bitwarden_account",
                "label": "Vault account",
                "payload": {
                    "email": stack.cognis.email,
                    "client_id": stack.cognis.api_client_id,
                    "client_secret": stack.cognis.api_client_secret,
                    "master_password": COGNIS_PASSWORD,
                },
            },
        )
        assert created.status_code == 200, created.text
        connection = app_client.post(
            f"{api}/credential-stores",
            headers=headers,
            json={
                "name": "Contract vault",
                "credential_id": "vault-account",
                "server": "custom",
                "base_url": stack.base_url,
            },
        )
        assert connection.status_code == 200, connection.text
        connection_id = connection.json()["connection_id"]

        draft = app_client.post(
            f"{api}/credential-stores/test",
            headers=headers,
            json={"server": "custom", "base_url": stack.base_url, "credential_id": "vault-account"},
        )
        tested = app_client.post(f"{api}/credential-stores/{connection_id}/test", headers=headers)
        for response in (draft, tested):
            assert response.status_code == 200, response.text
            assert response.json() == {
                "ok": True,
                "item_count": len(oracle_items),
                "collection_count": len(oracle_collections),
                "error_code": None,
            }
        listed = app_client.get(f"{api}/credential-stores", headers=headers).json()[0]
        assert listed["last_ok_at"] is not None and listed["last_error_code"] is None

        wrong = app_client.post(
            f"{api}/credential-stores/test",
            headers=headers,
            json={
                "server": "custom",
                "base_url": stack.base_url.replace("127.0.0.1", "localhost"),
                "credential_id": "vault-account",
            },
        )
        assert wrong.json()["ok"] is False and wrong.json()["error_code"] == "tls_error"

        link = app_client.app.state.providers.credentials  # type: ignore[attr-defined]

        async def request_link() -> str:
            notification = await app_client.app.state.notification_service.create(  # type: ignore[attr-defined]
                notification_type="credential_request",
                user_email=email,
                conversation_id="conv-contract",
                payload={
                    "credential_id": "contract-cred",
                    "kind": "username_password",
                    "label": "Contract",
                    "scope": "user",
                    "origin_agent_id": "a1",
                    "required_fields": [],
                    "link": {
                        "connection_id": connection_id,
                        "item_id": entry.item_id,
                        "item_name": "Shared item",
                        "item_type": "login",
                        "field_names": ["password", "username"],
                    },
                },
            )
            return str(notification.notification_id)

        notification_id = app_client.portal.call(request_link)  # type: ignore[union-attr]
        # The fenced approval path: the owner approves over REST, which links the item and
        # grants the requesting agent in one transaction.
        approved = app_client.post(
            f"{api}/notifications/{notification_id}/resolve",
            headers=headers,
            json={"decision": "approve"},
        )
        assert approved.status_code == 200, approved.text
        listed_credentials = app_client.get(f"{api}/credentials", headers=headers).json()
        assert [
            (row["credential_id"], row["source"])
            for row in listed_credentials
            if row["kind"] != "bitwarden_account"
        ] == [("contract-cred", "vaultwarden")]
        # The reporter stamps an event with the moment of the resolve. Earlier oracle reads by
        # the official CLI (same account) carry earlier dates and must not be counted.
        started = datetime.now(UTC)

        async def resolve() -> str:
            from cognis.models.agent import AgentDefinition, AgentPermissions
            from cognis.store.queries import get_agent

            async with app_client.app.state.session_factory() as session:  # type: ignore[attr-defined]
                stored = await get_agent(session, "a1")
            assert stored is not None
            granted = (stored.permissions or {}).get("allowed_credentials")
            assert granted == ["contract-cred"]  # what the approval wrote, not a test constant
            agent = AgentDefinition(
                agent_id="a1",
                owner_email=email,
                name="a1",
                permissions=AgentPermissions(allowed_credentials=granted),
            )
            # ``resolve_ref`` is the call the tool router makes for a ``$credential`` reference.
            resolution = await link.resolve_ref(
                "$credential:contract-cred.password", agent=agent, user_email=email
            )
            return str(resolution.value)

        assert app_client.portal.call(resolve) == entry.fields["password"]  # type: ignore[union-attr]
        state = app_client.get(f"{api}/credential-stores", headers=headers).json()[0]
        assert state["replica_state"] == "ready"

        # Browsing through ``list_credentials(store=...)`` and an operator's immediate link.
        from cognis.core.credential_link import link_as_operator, list_store_items

        note = stack.shared["note"]

        factory = app_client.app.state.session_factory  # type: ignore[attr-defined]
        requested = {
            "credential_id": "contract-note",
            "kind": "text",
            "label": "Contract note",
            "link": {"connection_id": connection_id, "item_id": note.item_id},
        }

        async def browse() -> None:
            listing, is_error = await list_store_items(
                link,
                user_email=email,
                agent_id="a1",
                arguments={"store": "Contract vault", "collection": "Shared"},
            )
            assert is_error is False
            assert listing["store"]["connection_id"] == connection_id
            assert {c["name"] for c in listing["collections"]} == {"Shared", RESTRICTED}
            assert {i["item_id"] for i in listing["items"]} == {
                shared_entry.item_id for shared_entry in stack.shared.values()
            }
            by_id = {i["item_id"]: i for i in listing["items"]}
            assert by_id[entry.item_id]["linked_credential_id"] == "contract-cred"
            assert all("operator_mode" not in i for i in listing["items"])
            for value in (entry.fields["password"], note.fields["notes"]):
                assert value not in json.dumps(listing)

            # Not an operator yet: no immediate link.
            assert (
                await link_as_operator(
                    factory, link, user_email=email, agent_id="a1", requested=requested
                )
                is None
            )

        app_client.portal.call(browse)  # type: ignore[union-attr]
        operators = app_client.put(
            f"{api}/credential-stores/{connection_id}/operators/a1",
            headers=headers,
            json={"mode": "read"},
        )
        assert operators.json() == [{"agent_id": "a1", "mode": "read"}]

        async def operate() -> None:
            linked = await link_as_operator(
                factory, link, user_email=email, agent_id="a1", requested=requested
            )
            assert linked is not None and linked.credential_id == "contract-note"
            listing, _ = await list_store_items(
                link,
                user_email=email,
                agent_id="a1",
                arguments={"store": connection_id, "query": "note"},
            )
            assert [(i["item_id"], i.get("operator_mode")) for i in listing["items"]] == [
                (note.item_id, "read")
            ]
            assert listing["items"][0]["linked_credential_id"] == "contract-note"

        app_client.portal.call(operate)  # type: ignore[union-attr]

        def stamp(moment: datetime) -> str:
            return moment.strftime("%Y-%m-%dT%H:%M:%S.000Z")

        viewed: list[dict[str, Any]] = []
        deadline = time.monotonic() + 30
        while not viewed:  # the reporter task sends in the background
            response = httpx.get(
                f"{stack.base_url}/api/organizations/{stack.org.id}/events",
                params={
                    "start": stamp(started - timedelta(minutes=1)),
                    "end": stamp(datetime.now(UTC) + timedelta(minutes=5)),
                },
                headers={
                    "Authorization": f"Bearer {stack.owner.access_token}",
                    "Bitwarden-Client-Version": "2026.11.2",
                },
                verify=str(stack.cert_path),
            )
            assert response.status_code == 200, response.text[:300]
            viewed = [
                event
                for event in response.json()["data"]
                if event["cipherId"] == entry.item_id
                and event["type"] == 1107
                and datetime.fromisoformat(event["date"]) >= started - timedelta(seconds=1)
            ]
            assert time.monotonic() < deadline, "no viewed event reached the log"
            if not viewed:
                time.sleep(0.5)
        assert len(viewed) == 1
        assert viewed[0]["actingUserId"] == stack.cognis.user_id
        assert viewed[0]["deviceType"] == 25
        assert viewed[0]["organizationId"] == stack.org.id
