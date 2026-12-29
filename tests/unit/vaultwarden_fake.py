"""A fake Bitwarden server with real EncString cryptography, shared by Vaultwarden tests."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections.abc import Callable
from typing import Any

import httpx

from cognis.providers.credentials.vaultwarden import VaultwardenClient
from cognis.providers.credentials.vaultwarden_servers import endpoints_for
from tests.contract.vaultwarden_support import b64, enc_rsa, enc_string, make_rsa_keypair, stretch

EMAIL = "service@example.org"
MASTER_PASSWORD = "unit-master-password-7f3a"
CLIENT_SECRET = "unit-client-secret-91bc"
ORG_ID = "00000000-0000-4000-8000-0000000000a1"
COLLECTION_ID = "00000000-0000-4000-8000-0000000000c1"
COLLECTION_NAME = "Team"
KDF_ITERATIONS = 1000
BASE_URL = "https://vault.example.org"
# The account payload of a ``bitwarden_account`` credential that signs in to the fake server.
ACCOUNT_PAYLOAD = {
    "email": EMAIL,
    "client_id": "user.00000000-0000-4000-8000-000000000001",
    "client_secret": CLIENT_SECRET,
    "master_password": MASTER_PASSWORD,
}
PASSWORD_PLAINTEXT = "hunter2-plaintext-4d1e"


class FakeServer:
    """A minimal Bitwarden server: prelogin, client_credentials token, revision, sync."""

    def __init__(self) -> None:
        master_key = hashlib.pbkdf2_hmac(
            "sha256", MASTER_PASSWORD.encode(), EMAIL.encode(), KDF_ITERATIONS, 32
        )
        self.user_key = os.urandom(64)
        self.org_key = os.urandom(64)
        private_der, public_der = make_rsa_keypair()
        self.wrapped_user_key = enc_string(stretch(master_key), self.user_key)
        self.wrapped_private_key = enc_string(self.user_key, private_der)
        self.wrapped_org_key = enc_rsa(public_der, self.org_key)
        self.good_wrapped_org_key = self.wrapped_org_key
        self.ciphers: list[dict[str, Any]] = []
        self.collections: list[dict[str, Any]] = [
            {
                "id": COLLECTION_ID,
                "organizationId": ORG_ID,
                "name": enc_string(self.org_key, COLLECTION_NAME.encode()),
            }
        ]
        self.revision = 1000
        self.online = True
        self.token_status = 200
        self.token_calls = 0
        self.sync_calls = 0
        self.reject_next_api_call = False
        self.api_status = 200
        # One-shot behaviors for the next API calls: "401", "503", "timeout" or "malformed".
        self.api_queue: list[str] = []
        self.token_mutator: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        self.api_calls = 0
        self.token_gate: asyncio.Event | None = None
        self.token_gate_call = 0  # the 1-based token call number that hangs
        self.token_entered = asyncio.Event()
        self.token_user_key: str | None = None
        self.sync_gate: asyncio.Event | None = None
        self.sync_entered = asyncio.Event()
        self.revision_gate: asyncio.Event | None = None
        self.revision_entered = asyncio.Event()
        self.sync_ciphers: Any = None
        self.failure_body = ""
        self.events: list[dict[str, Any]] = []
        self.events_status = 200

    def item_key_cipher(self, **overrides: Any) -> dict[str, Any]:
        """A cipher whose fields are encrypted with its own item key (as bw 2026.x does)."""
        item_key = os.urandom(64)
        cipher = self._base_cipher(item_key, **overrides)
        cipher["key"] = enc_string(self.org_key, item_key)
        return cipher

    def legacy_cipher(self, **overrides: Any) -> dict[str, Any]:
        """A cipher without a per-item key: fields are encrypted with the org key."""
        return self._base_cipher(self.org_key, **overrides)

    def _base_cipher(
        self,
        key: bytes,
        *,
        name: str = "Item",
        login: dict[str, str | None] | None = None,
        notes: str | None = None,
        fields: list[tuple[str, str | None, int]] | None = None,
        cipher_type: int = 1,
        ssh_key: dict[str, str] | None = None,
        deleted: bool = False,
        view_password: bool = True,
    ) -> dict[str, Any]:
        def enc(value: str | None) -> str | None:
            return None if value is None else enc_string(key, value.encode())

        login = login or {}
        cipher: dict[str, Any] = {
            "id": f"00000000-0000-4000-8000-{len(self.ciphers) + 1:012d}",
            "type": cipher_type,
            "organizationId": ORG_ID,
            "collectionIds": [COLLECTION_ID],
            "name": enc(name),
            "notes": enc(notes),
            "revisionDate": "2026-12-22T10:00:00.000000Z",
            "deletedDate": "2026-12-22T11:00:00.000000Z" if deleted else None,
            "viewPassword": view_password,
            "fields": [
                {"name": enc(field_name), "value": enc(value), "type": field_type}
                for field_name, value, field_type in fields or []
            ],
            "login": None,
            "sshKey": None,
        }
        if cipher_type == 1:
            cipher["login"] = {
                "username": enc(login.get("username")),
                "password": enc(login.get("password")),
                "totp": enc(login.get("totp")),
                "uris": [{"uri": enc(login["uri"])}] if login.get("uri") else [],
            }
        if ssh_key:
            cipher["sshKey"] = {
                "privateKey": enc(ssh_key["private"]),
                "publicKey": enc(ssh_key["public"]),
            }
        return cipher

    def add(self, cipher: dict[str, Any]) -> str:
        self.ciphers.append(cipher)
        self.revision += 1
        return str(cipher["id"])

    async def handler(self, request: httpx.Request) -> httpx.Response:
        if not self.online:
            raise httpx.ConnectError("connection refused", request=request)
        if self.failure_body:
            return httpx.Response(500, text=self.failure_body)
        path = request.url.path
        assert request.headers.get("Bitwarden-Client-Version")
        if path == "/identity/accounts/prelogin":
            return httpx.Response(
                200,
                json={
                    "kdf": 0,
                    "kdfIterations": KDF_ITERATIONS,
                    "kdfMemory": None,
                    "kdfParallelism": None,
                },
            )
        if path == "/identity/connect/token":
            if self.token_gate is not None and self.token_calls + 1 == self.token_gate_call:
                self.token_entered.set()
                await self.token_gate.wait()
            self.token_calls += 1
            form = dict(httpx.QueryParams(request.content.decode()))
            assert form["grant_type"] == "client_credentials"
            assert form["scope"] == "api"
            assert form["deviceType"] == "25"
            if self.token_status != 200 or form["client_secret"] != CLIENT_SECRET:
                return httpx.Response(
                    self.token_status if self.token_status != 200 else 400,
                    json={"message": f"Incorrect client_secret {form['client_secret']}"},
                )
            body: dict[str, Any] = {
                "access_token": f"token-{self.token_calls}",
                "expires_in": 7200,
                "Key": self.token_user_key or self.wrapped_user_key,
                "PrivateKey": self.wrapped_private_key,
            }
            if self.token_mutator is not None and self.token_calls > 1:
                body = self.token_mutator(body)
            return httpx.Response(200, json=body)
        assert request.headers["Authorization"].startswith("Bearer token-")
        if path == "/events/collect":
            if self.events_status != 200:
                return httpx.Response(self.events_status, text="denied")
            self.events.extend(json.loads(request.content))
            return httpx.Response(200)
        self.api_calls += 1
        if self.api_queue:
            action = self.api_queue.pop(0)
            if action == "timeout":
                raise httpx.ReadTimeout(f"timed out {request.url} {CLIENT_SECRET}", request=request)
            if action == "malformed":
                return httpx.Response(200, text=f"garbage {CLIENT_SECRET}")
            if action == "empty_object":
                return httpx.Response(200, json={})
            if action == "bad_org_key":
                return httpx.Response(
                    200,
                    json={
                        "ciphers": self.ciphers,
                        "profile": {
                            "organizations": [{"id": ORG_ID, "key": "4." + b64(os.urandom(256))}]
                        },
                    },
                )
            if action != "pass":  # "pass" continues with the normal response below
                return httpx.Response(int(action), text="queued")
        if self.api_status != 200:
            return httpx.Response(self.api_status, text="denied")
        if self.reject_next_api_call:
            self.reject_next_api_call = False
            return httpx.Response(401, text="expired")
        if path == "/api/accounts/revision-date":
            if self.revision_gate is not None:
                self.revision_entered.set()
                await self.revision_gate.wait()
            return httpx.Response(200, text=str(self.revision))
        if path == "/api/sync":
            self.sync_calls += 1
            if self.sync_gate is not None:
                self.sync_entered.set()
                await self.sync_gate.wait()
            return httpx.Response(
                200,
                json={
                    "ciphers": self.ciphers if self.sync_ciphers is None else self.sync_ciphers,
                    "collections": self.collections,
                    "profile": {"organizations": [{"id": ORG_ID, "key": self.wrapped_org_key}]},
                },
            )
        return httpx.Response(404)


def make_vaultwarden_client(server: FakeServer, **overrides: Any) -> VaultwardenClient:
    arguments: dict[str, Any] = {
        "endpoints": endpoints_for("custom", BASE_URL),
        "email": EMAIL,
        "client_id": "user.00000000-0000-4000-8000-000000000001",
        "client_secret": CLIENT_SECRET,
        "master_password": MASTER_PASSWORD,
        "device_identifier": "00000000-0000-4000-8000-0000000000d1",
        "device_name": "unit-test",
        "http_client": httpx.AsyncClient(transport=httpx.MockTransport(server.handler)),
    }
    return VaultwardenClient(**{**arguments, **overrides})
