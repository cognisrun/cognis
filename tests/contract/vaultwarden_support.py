"""Bitwarden protocol helpers for the Vaultwarden contract test fixture.

This is deliberately independent of ``cognis.providers.credentials.vaultwarden``:
it only creates accounts, organizations and memberships so that the real
``bw`` CLI and the Cognis client can be compared against it. The official
``bw`` CLI is the oracle that validates the fixture's cryptography.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import ipaddress
import os
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from argon2.low_level import Type, hash_secret_raw
from cryptography import x509
from cryptography.hazmat.primitives import hashes, padding, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.hkdf import HKDFExpand
from cryptography.x509.oid import NameOID

PBKDF2_ITERATIONS = 600_000
ARGON2_ITERATIONS = 3
ARGON2_MEMORY_MIB = 64
ARGON2_PARALLELISM = 4

# Fixture account administration mimics the web vault (9 = Chrome browser)

FIXTURE_DEVICE_TYPE = "9"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def enc_string(key: bytes, plaintext: bytes) -> str:
    """Encrypt as EncString type 2 (AES-256-CBC + HMAC-SHA256) with a 64-byte key."""
    assert len(key) == 64
    iv = os.urandom(16)
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key[:32]), modes.CBC(iv)).encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    mac = hmac.new(key[32:], iv + ciphertext, hashlib.sha256).digest()
    return f"2.{b64(iv)}|{b64(ciphertext)}|{b64(mac)}"


def enc_rsa(public_key_der: bytes, plaintext: bytes) -> str:
    """Encrypt as EncString type 4 (RSA-2048-OAEP-SHA1)."""
    public_key = serialization.load_der_public_key(public_key_der)
    assert isinstance(public_key, rsa.RSAPublicKey)
    ciphertext = public_key.encrypt(
        plaintext,
        asym_padding.OAEP(
            mgf=asym_padding.MGF1(algorithm=hashes.SHA1()),  # noqa: S303
            algorithm=hashes.SHA1(),  # noqa: S303
            label=None,
        ),
    )
    return f"4.{b64(ciphertext)}"


def totp_code(base32_secret: str, *, digits: int = 6, period: int = 30) -> str:
    key = base64.b32decode(base32_secret.upper() + "=" * ((8 - len(base32_secret) % 8) % 8))
    digest = hmac.new(key, struct.pack(">Q", int(time.time() // period)), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**digits).zfill(digits)


def write_self_signed_certificate(directory: Path) -> tuple[Path, Path]:
    """Write a throwaway certificate valid for https://127.0.0.1 (the bw CLI refuses http)."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    cert_path = directory / "cert.pem"
    key_path = directory / "key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    # The container runs as a different user than the test process.
    directory.chmod(0o755)
    cert_path.chmod(0o644)
    key_path.chmod(0o644)
    return cert_path, key_path


@dataclass
class Account:
    email: str
    password: str
    kdf: int  # 0 = PBKDF2, 1 = Argon2id
    user_key: bytes = field(default_factory=lambda: os.urandom(64))
    private_key_der: bytes = b""
    public_key_der: bytes = b""
    master_key: bytes = b""
    password_hash: str = ""
    user_id: str = ""
    api_client_id: str = ""
    api_client_secret: str = ""
    access_token: str = ""

    def kdf_params(self) -> dict[str, Any]:
        if self.kdf == 0:
            return {"kdf": 0, "kdfIterations": PBKDF2_ITERATIONS}
        return {
            "kdf": 1,
            "kdfIterations": ARGON2_ITERATIONS,
            "kdfMemory": ARGON2_MEMORY_MIB,
            "kdfParallelism": ARGON2_PARALLELISM,
        }


def derive_master_key(account: Account) -> bytes:
    password = account.password.encode()
    email = account.email.strip().lower().encode()
    if account.kdf == 0:
        return hashlib.pbkdf2_hmac("sha256", password, email, PBKDF2_ITERATIONS, 32)
    return hash_secret_raw(
        password,
        hashlib.sha256(email).digest(),
        time_cost=ARGON2_ITERATIONS,
        memory_cost=ARGON2_MEMORY_MIB * 1024,
        parallelism=ARGON2_PARALLELISM,
        hash_len=32,
        type=Type.ID,
    )


def stretch(master_key: bytes) -> bytes:
    enc = HKDFExpand(algorithm=hashes.SHA256(), length=32, info=b"enc").derive(master_key)
    mac = HKDFExpand(algorithm=hashes.SHA256(), length=32, info=b"mac").derive(master_key)
    return enc + mac


def make_rsa_keypair() -> tuple[bytes, bytes]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_der = private.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public_der = private.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private_der, public_der


@dataclass
class Org:
    id: str
    key: bytes
    collections: dict[str, str] = field(default_factory=dict)


class VaultwardenAdmin:
    """Minimal synchronous API driver for fixture setup."""

    def __init__(self, base_url: str, ca_cert: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.http = httpx.Client(timeout=60.0, verify=ca_cert)

    def close(self) -> None:
        self.http.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        account: Account | None = None,
        json: Any = None,
        data: dict[str, str] | None = None,
        expect: tuple[int, ...] = (200,),
    ) -> Any:
        headers = {"Device-Type": FIXTURE_DEVICE_TYPE, "Bitwarden-Client-Version": "2026.11.2"}
        if account is not None:
            headers["Authorization"] = f"Bearer {account.access_token}"
        response = self.http.request(
            method, self.base_url + path, headers=headers, json=json, data=data
        )
        if response.status_code not in expect:
            raise AssertionError(
                f"{method} {path} -> {response.status_code}: {response.text[:500]}"
            )
        if not response.content:
            return None
        content_type = response.headers.get("content-type", "")
        return response.json() if "json" in content_type else response.text

    def register(self, account: Account) -> None:
        account.master_key = derive_master_key(account)
        account.password_hash = b64(
            hashlib.pbkdf2_hmac("sha256", account.master_key, account.password.encode(), 1, 32)
        )
        account.private_key_der, account.public_key_der = make_rsa_keypair()
        stretched = stretch(account.master_key)
        token = self.request(
            "POST",
            "/identity/accounts/register/send-verification-email",
            json={"email": account.email, "name": account.email, "receiveMarketingEmails": False},
        )
        body: dict[str, Any] = {
            "email": account.email,
            "emailVerificationToken": token,
            "masterPasswordHash": account.password_hash,
            "masterPasswordHint": None,
            "userSymmetricKey": enc_string(stretched, account.user_key),
            "userAsymmetricKeys": {
                "publicKey": b64(account.public_key_der),
                "encryptedPrivateKey": enc_string(account.user_key, account.private_key_der),
            },
            **account.kdf_params(),
        }
        self.request("POST", "/identity/accounts/register/finish", json=body)

    def login(self, account: Account) -> None:
        token = self.request(
            "POST",
            "/identity/connect/token",
            data={
                "grant_type": "password",
                "username": account.email,
                "password": account.password_hash,
                "scope": "api offline_access",
                "client_id": "web",
                "deviceType": FIXTURE_DEVICE_TYPE,
                "deviceIdentifier": "00000000-0000-4000-8000-000000000001",
                "deviceName": "contract-fixture",
            },
        )
        account.access_token = token["access_token"]

    def create_organization(self, owner: Account, name: str, collection_names: list[str]) -> Org:
        org_key = os.urandom(64)
        private_der, public_der = make_rsa_keypair()
        created = self.request(
            "POST",
            "/api/organizations",
            account=owner,
            json={
                "name": name,
                "billingEmail": owner.email,
                "collectionName": enc_string(org_key, b"Default"),
                "key": enc_rsa(owner.public_key_der, org_key),
                "keys": {
                    "publicKey": b64(public_der),
                    "encryptedPrivateKey": enc_string(org_key, private_der),
                },
                "planType": 0,
            },
        )
        org = Org(id=created["id"], key=org_key)
        for collection_name in collection_names:
            collection = self.request(
                "POST",
                f"/api/organizations/{org.id}/collections",
                account=owner,
                json={
                    "name": enc_string(org_key, collection_name.encode()),
                    "externalId": None,
                    "groups": [],
                    "users": [],
                },
            )
            org.collections[collection_name] = collection["id"]
        return org

    def add_confirmed_member(
        self,
        owner: Account,
        org: Org,
        member: Account,
        collection_names: list[str],
        *,
        hide_passwords_in: tuple[str, ...] = (),
        editable_in: tuple[str, ...] = (),
    ) -> None:
        """Invite ``member`` with "Can view" on the named collections and confirm.

        Collections in ``hide_passwords_in`` are granted "except passwords", those in
        ``editable_in`` as "Can edit".
        """
        self.request(
            "POST",
            f"/api/organizations/{org.id}/users/invite",
            account=owner,
            json={
                "emails": [member.email],
                "type": 2,
                "accessAll": False,
                "collections": [
                    {
                        "id": org.collections[name],
                        "readOnly": name not in editable_in,
                        "hidePasswords": name in hide_passwords_in,
                        "manage": False,
                    }
                    for name in collection_names
                ],
                "groups": [],
                "permissions": {},
            },
            expect=(200, 204),
        )
        members = self.request(
            "GET", f"/api/organizations/{org.id}/users?includeCollections=true", account=owner
        )["data"]
        entry = next(item for item in members if item["email"] == member.email)
        # Without SMTP, Vaultwarden marks the invitation as already accepted.
        assert entry["status"] == 1, entry
        public_key = self.request("GET", f"/api/users/{entry['userId']}/public-key", account=owner)
        self.request(
            "POST",
            f"/api/organizations/{org.id}/users/{entry['id']}/confirm",
            account=owner,
            json={"key": enc_rsa(base64.b64decode(public_key["publicKey"]), org.key)},
            expect=(200, 204),
        )

    def issue_api_key(self, account: Account) -> None:
        profile = self.request("GET", "/api/accounts/profile", account=account)
        result = self.request(
            "POST",
            "/api/accounts/api-key",
            account=account,
            json={"masterPasswordHash": account.password_hash},
        )
        account.user_id = profile["id"]
        account.api_client_id = f"user.{profile['id']}"
        account.api_client_secret = result["apiKey"]

    def enable_authenticator_2fa(self, account: Account) -> str:
        current = self.request(
            "POST",
            "/api/two-factor/get-authenticator",
            account=account,
            json={"masterPasswordHash": account.password_hash},
        )
        secret = current["authenticator"]["key"]
        self.request(
            "PUT",
            "/api/two-factor/authenticator",
            account=account,
            json={
                "masterPasswordHash": account.password_hash,
                "key": secret,
                "token": totp_code(secret),
                "userVerificationToken": current["userVerificationToken"],
            },
        )
        return str(secret)

    def create_org_login_without_item_key(
        self,
        owner: Account,
        org: Org,
        collection_name: str,
        *,
        name: str,
        username: str,
        password: str,
    ) -> str:
        """Create an org login encrypted directly with the org key (no per-item ``key``)."""

        def enc(value: str) -> str:
            return enc_string(org.key, value.encode())

        created = self.request(
            "POST",
            "/api/ciphers/create",
            account=owner,
            json={
                "cipher": {
                    "type": 1,
                    "organizationId": org.id,
                    "name": enc(name),
                    "notes": None,
                    "favorite": False,
                    "folderId": None,
                    "reprompt": 0,
                    "fields": [],
                    "login": {
                        "username": enc(username),
                        "password": enc(password),
                        "totp": None,
                        "uris": [],
                    },
                },
                "collectionIds": [org.collections[collection_name]],
            },
        )
        assert not created.get("key"), "fixture cipher must not carry an item key"
        return str(created["id"])

    def create_personal_login(
        self, account: Account, *, name: str, username: str, password: str
    ) -> str:
        """Create a personal login encrypted with the user key (no per-item ``key``)."""

        def enc(value: str) -> str:
            return enc_string(account.user_key, value.encode())

        created = self.request(
            "POST",
            "/api/ciphers",
            account=account,
            json={
                "type": 1,
                "name": enc(name),
                "notes": None,
                "favorite": False,
                "folderId": None,
                "reprompt": 0,
                "fields": [],
                "login": {
                    "username": enc(username),
                    "password": enc(password),
                    "totp": None,
                    "uris": [],
                },
            },
        )
        return str(created["id"])
