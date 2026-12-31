"""Vaultwarden (Bitwarden-compatible) protocol client.

The client signs in as a service account with its personal API key and the master
password, keeps the user key, the organization keys and an *encrypted* snapshot of
``/api/sync`` in memory, and decrypts single fields on demand. The master key and the
master password are discarded once :meth:`VaultwardenClient.unlock` finishes.

Protocol facts were verified against Vaultwarden 1.38.0 (see
``tests/contract/test_vaultwarden_contract.py``):

* every identity request needs a ``Bitwarden-Client-Version`` header;
* ``client_credentials`` login returns PascalCase ``Key`` and ``PrivateKey``, identical on
  every login of the account;
* ``/api/sync`` and the cipher objects use camelCase;
* Vaultwarden silently accepts any ``deviceType``; ``25`` is the Bitwarden "Linux CLI".

The client talks to three services (identity, api, events) whose base URLs come from
:class:`VaultwardenEndpoints`; request paths carry no service prefix (``/connect/token``,
``/sync``, ``/collect``), as in the official Bitwarden clients. Self-hosted servers put the
three services under ``/identity``, ``/api`` and ``/events`` of one host, the Bitwarden cloud
gives each its own host.

Writes (:meth:`VaultwardenClient.create_item`, ``update_item``, ``trash_item``) belong to one
request of a person and may be repeated with the same ``request_id``. The server knows no
idempotency key, so the first half of every IV a write uses is derived from the item's parent
key and that ID: after a lost answer or on a repeated call the client recognizes its own write
in what the vault holds instead of creating a second item. Nobody without the key can tell.

Diagnostics are redacted: transport, parse and crypto failures are translated into typed
errors without chaining the original exception, and messages carry only the operation, the
HTTP status or the exception class name, never a URL, a response body or a value.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hashlib
import hmac
import os
import re
import ssl
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar
from urllib.parse import urlsplit

import httpx
from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives import hashes, padding, serialization
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.hkdf import HKDFExpand

from cognis.logging import get_logger
from cognis.models.credential import CredentialAccessError
from cognis.providers.credentials.totp import generate_totp, totp_payload_from_uri

logger = get_logger(__name__)

_T = TypeVar("_T")
# ASCII digits only: str.isdigit()/isdecimal() also accept characters such as "²" that int() rejects.
_ENC_TYPE_RE = re.compile(r"[0-9]{1,3}")
_ASCII_DIGITS_RE = re.compile(r"[0-9]+")
# A bearer token is printable ASCII without whitespace or control characters.
_ACCESS_TOKEN_RE = re.compile(r"[\x21-\x7e]{1,8192}")
_MAX_TOKEN_LIFETIME_SECONDS = 30 * 24 * 3600
_USER_KEY_CIPHERTEXT_SIZE = 80
_B64_RE = r"[A-Za-z0-9+/]*={0,2}"
_SYMMETRIC_ENC_STRING_RE = re.compile(rf"2\.{_B64_RE}\|{_B64_RE}\|{_B64_RE}")

CLIENT_NAME = "cli"
# Vaultwarden answers identity requests without a ``Bitwarden-Client-Version`` header with
# HTTP 400 ("version_header_missing"), so the client must always send one. The value is the
# Bitwarden CLI release that the contract test uses as its oracle.
CLIENT_VERSION = "2026.11.2"
DEVICE_TYPE_LINUX_CLI = 25
# Bitwarden EventType.Cipher_ClientViewed (Vaultwarden: EventType::CipherClientViewed = 1107).
EVENT_CIPHER_CLIENT_VIEWED = 1107

KDF_PBKDF2 = 0
KDF_ARGON2ID = 1
# Upper bounds protect the controller from a server that asks for an absurd KDF cost.
_MAX_PBKDF2_ITERATIONS = 10_000_000
_MAX_ARGON2_ITERATIONS = 20
_MAX_ARGON2_MEMORY_MIB = 2048
_MAX_ARGON2_PARALLELISM = 64

_ENC_AES_CBC_256_HMAC_SHA256 = 2
_ENC_RSA_2048_OAEP_SHA1 = 4

_CIPHER_LOGIN = 1
_CIPHER_SECURE_NOTE = 2
_CIPHER_SSH_KEY = 5
_ITEM_TYPE_NAMES = {
    _CIPHER_LOGIN: "login",
    _CIPHER_SECURE_NOTE: "secure_note",
    _CIPHER_SSH_KEY: "ssh_key",
}
# Custom field types: 0 text, 1 hidden, 2 boolean, 3 linked (no value of its own).
_VALUE_FIELD_TYPES = {0, 1, 2}
_CUSTOM_FIELD_PREFIX = "fields."
# Fields hidden from members whose collection permission is "Can view, except passwords".
_PASSWORD_PROTECTED_FIELDS = frozenset({"password", "otp"})
# The login fields a write may set. A one-time code seed is not one of them: a person asked for
# it would type a code.
_LOGIN_FIELDS = ("username", "password")

# What a cipher response carries on top of the data a client owns. Everything else goes back
# unchanged with an update, so nothing another client stored in the item is lost.
_RESPONSE_ONLY_FIELDS = frozenset(
    {
        "id",
        "object",
        "attachments",
        "collectionIds",
        "creationDate",
        "data",
        "deletedDate",
        "edit",
        "organizationUseTotp",
        "permissions",
        "revisionDate",
        "viewPassword",
    }
)
_PASSWORD_HISTORY_LENGTH = 5
_REQUEST_MARK_SIZE = 8
# How often, how long apart and for how long at most the vault is asked what became of a write
# without an answer. A person waits for it.
_WRITE_CHECK_DELAYS = (0.5, 2.0, 5.0)
_WRITE_CHECK_TIMEOUT = 20.0


class VaultwardenError(Exception):
    """Base class. Messages never contain secrets, response bodies or decrypted values."""


class VaultwardenConfigurationError(VaultwardenError):
    """The client was constructed with an unusable or unsafe configuration."""


class VaultwardenLockedError(VaultwardenError):
    """The client has not been unlocked."""


class VaultwardenUnavailableError(VaultwardenError):
    """Vaultwarden could not be reached or answered with a server error."""


class VaultwardenTlsError(VaultwardenUnavailableError):
    """The TLS handshake failed (untrusted or mismatching certificate, protocol error)."""


class VaultwardenRateLimitedError(VaultwardenUnavailableError):
    """Vaultwarden answered 429."""


class VaultwardenSnapshotExpiredError(VaultwardenUnavailableError):
    """Vaultwarden is unreachable and the snapshot is older than the allowed staleness."""


class VaultwardenAuthError(VaultwardenError):
    """Vaultwarden rejected the service account credentials."""


class VaultwardenKeysChangedError(VaultwardenAuthError):
    """The account keys changed on the server; a new client has to unlock again."""


class VaultwardenProtocolError(VaultwardenError):
    """Vaultwarden answered with an unexpected response shape or status."""


class VaultwardenUnsupportedKdfError(VaultwardenProtocolError):
    """The account uses a key derivation this client does not support or refuses to run."""


class VaultwardenCryptoError(VaultwardenError):
    """Decryption failed, for example because a MAC did not verify."""


class VaultwardenUnsupportedEncStringError(VaultwardenCryptoError):
    """An EncString uses a type this client does not implement."""


class VaultwardenItemNotFoundError(VaultwardenError):
    """The item is not part of the snapshot."""


class VaultwardenFieldNotFoundError(VaultwardenError):
    """The item has no such field."""


class VaultwardenFieldNotPermittedError(VaultwardenError):
    """The account may not read this field ("Can view, except passwords")."""


class VaultwardenNotWritableError(VaultwardenError):
    """The account may not change this item, or may not add items to this collection."""


class VaultwardenItemChangedError(VaultwardenError):
    """The item is no longer the one the caller saw; nothing was written."""


class VaultwardenItemExistsError(VaultwardenError):
    """An item with this name was added since the request was made; nothing was written."""


class VaultwardenWriteUncertainError(VaultwardenUnavailableError):
    """The vault stopped answering during a write, so its outcome is unknown.

    Repeating the call with the same ``request_id`` is safe.
    """


class VaultwardenAmbiguousFieldError(VaultwardenError):
    """Several custom fields of the item share the requested name."""


class VaultwardenTotpError(VaultwardenError):
    """The stored TOTP secret cannot be turned into a code."""


@dataclass(frozen=True)
class VaultwardenItem:
    """Item metadata. Never carries a secret value."""

    item_id: str
    name: str
    item_type: str
    organization_id: str | None
    collection_ids: tuple[str, ...]
    field_names: tuple[str, ...]
    # Only the origin (scheme, host, port) of each URI; paths and queries can hold secrets.
    uri_origins: tuple[str, ...]
    revision_date: datetime | None
    # Lists a URI without a readable host, which ``uri_origins`` leaves out.
    unreadable_uri: bool = False


@dataclass(frozen=True)
class VaultwardenCollection:
    """A collection the account can see. The name is an EncString under the organization key."""

    collection_id: str
    name: str
    organization_id: str
    # Whether the account may add items here and read their passwords back.
    writable: bool = False


@dataclass(frozen=True)
class VaultwardenNewItem:
    """An item to create. ``fields`` are named like the ones :meth:`resolve` reads."""

    name: str
    # "login" or "secure_note"
    item_type: str
    fields: Mapping[str, str] = field(repr=False)
    uri: str | None = None


@dataclass(frozen=True)
class SnapshotStatus:
    """State of the in-memory snapshot, see :meth:`VaultwardenClient.status`."""

    stale: bool
    synced_at: datetime
    verified_at: datetime
    age: timedelta
    # Items of the snapshot that cannot be decrypted; they are not listed or resolvable.
    unreadable_items: int
    # Readable items and collections of the account; counts only, never names.
    item_count: int
    collection_count: int


@dataclass(frozen=True)
class _Snapshot:
    """Encrypted sync data published together with the keys that open it."""

    ciphers: dict[str, dict[str, Any]] = field(repr=False)
    user_key: bytes = field(repr=False)
    org_keys: dict[str, bytes] = field(repr=False)
    unreadable: frozenset[str]
    # Entries without a usable id cannot be addressed; they only count as unreadable.
    unaddressable: int
    collection_count: int
    revision: str
    synced_at: datetime
    verified_at: datetime
    verified_monotonic: float
    # Raw (encrypted) collection entries of the sync; names are decrypted on demand.
    collections: tuple[dict[str, Any], ...] = field(default=(), repr=False)

    @property
    def unreadable_count(self) -> int:
        return len(self.unreadable) + self.unaddressable

    @property
    def item_count(self) -> int:
        return len(self.ciphers) - len(self.unreadable)


@dataclass(frozen=True)
class _Kdf:
    kind: int
    iterations: int
    memory_mib: int | None
    parallelism: int | None


# ---------------------------------------------------------------------------
# Cryptography
# ---------------------------------------------------------------------------


def _split_enc_string(value: str) -> tuple[int, list[bytes]]:
    header, dot, body = value.partition(".")
    if not dot or not _ENC_TYPE_RE.fullmatch(header):
        raise VaultwardenUnsupportedEncStringError("EncString has no type prefix")
    enc_type = int(header)
    if enc_type not in (_ENC_AES_CBC_256_HMAC_SHA256, _ENC_RSA_2048_OAEP_SHA1):
        raise VaultwardenUnsupportedEncStringError(f"Unsupported EncString type {enc_type}")
    parts: list[bytes] | None
    try:
        parts = [base64.b64decode(part, validate=True) for part in body.split("|")]
    except (binascii.Error, ValueError):
        parts = None
    # Raised outside the except block so the low-level error is not kept as __context__.
    if parts is None:
        raise VaultwardenCryptoError("EncString is not valid base64")
    return enc_type, parts


def _is_symmetric_enc_string(value: str, *, ciphertext_size: int | None = None) -> bool:
    """Shape check of an EncString type 2 that never raises and never decrypts.

    ``ciphertext_size`` pins the exact ciphertext length; otherwise any nonzero multiple of
    the AES block size is accepted.
    """

    if not _SYMMETRIC_ENC_STRING_RE.fullmatch(value):
        return False
    try:
        _, parts = _split_enc_string(value)
    except VaultwardenError:
        return False
    iv, ciphertext, mac = parts if len(parts) == 3 else (b"", b"", b"")
    if ciphertext_size is not None and len(ciphertext) != ciphertext_size:
        return False
    return len(iv) == 16 and len(mac) == 32 and len(ciphertext) > 0 and len(ciphertext) % 16 == 0


def decrypt_enc_string(value: str, key: bytes) -> bytes:
    """Decrypt an EncString type 2 (AES-256-CBC + HMAC-SHA256) with a 64-byte key."""

    enc_type, parts = _split_enc_string(value)
    if enc_type != _ENC_AES_CBC_256_HMAC_SHA256:
        raise VaultwardenUnsupportedEncStringError(
            f"EncString type {enc_type} is not a symmetric type"
        )
    if len(parts) != 3 or len(parts[0]) != 16 or len(parts[2]) != 32 or not parts[1]:
        raise VaultwardenCryptoError("Malformed EncString type 2")
    if len(key) != 64:
        raise VaultwardenCryptoError("Symmetric key must be 64 bytes")
    iv, ciphertext, mac = parts
    expected = hmac.new(key[32:], iv + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(expected, mac):
        raise VaultwardenCryptoError("EncString MAC verification failed")
    if len(ciphertext) % 16:
        raise VaultwardenCryptoError("EncString ciphertext has an invalid length")
    decryptor = Cipher(algorithms.AES(key[:32]), modes.CBC(iv)).decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    try:
        return unpadder.update(padded) + unpadder.finalize()
    except ValueError:
        pass
    raise VaultwardenCryptoError("EncString padding is invalid")


def encrypt_enc_string(plaintext: bytes, key: bytes, *, mark: bytes = b"") -> str:
    """Encrypt as an EncString type 2; ``mark`` becomes the start of the IV."""

    if len(key) != 64 or len(mark) > _REQUEST_MARK_SIZE:
        raise VaultwardenCryptoError("Symmetric key must be 64 bytes")
    iv = mark + os.urandom(16 - len(mark))
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key[:32]), modes.CBC(iv)).encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    mac = hmac.new(key[32:], iv + ciphertext, hashlib.sha256).digest()
    return "2." + "|".join(base64.b64encode(part).decode() for part in (iv, ciphertext, mac))


def _request_mark(key: bytes, request_id: str) -> bytes:
    message = b"cognis-vault-write:" + request_id.encode()
    return hmac.new(key[32:], message, hashlib.sha256).digest()[:_REQUEST_MARK_SIZE]


def _has_mark(value: Any, mark: bytes) -> bool:
    if not isinstance(value, str) or not _is_symmetric_enc_string(value):
        return False
    return _split_enc_string(value)[1][0].startswith(mark)


def _decrypt_rsa(value: str, private_key: rsa.RSAPrivateKey) -> bytes:
    """Decrypt an EncString type 4 (RSA-2048-OAEP-SHA1)."""

    enc_type, parts = _split_enc_string(value)
    if enc_type != _ENC_RSA_2048_OAEP_SHA1:
        raise VaultwardenUnsupportedEncStringError(f"EncString type {enc_type} is not an RSA type")
    if len(parts) != 1:
        raise VaultwardenCryptoError("Malformed EncString type 4")
    try:
        return private_key.decrypt(
            parts[0],
            asym_padding.OAEP(
                mgf=asym_padding.MGF1(algorithm=hashes.SHA1()),  # noqa: S303
                algorithm=hashes.SHA1(),  # noqa: S303
                label=None,
            ),
        )
    except ValueError:
        pass
    raise VaultwardenCryptoError("RSA decryption failed")


def _decrypt_text(value: str, key: bytes) -> str:
    plaintext = decrypt_enc_string(value, key)
    try:
        return plaintext.decode("utf-8")
    except UnicodeDecodeError:
        pass
    raise VaultwardenCryptoError("Decrypted value is not valid UTF-8")


def _derive_master_key(password: str, email: str, kdf: _Kdf) -> bytes:
    password_bytes = password.encode("utf-8")
    salt = email.strip().lower().encode("utf-8")
    if kdf.kind == KDF_PBKDF2:
        return hashlib.pbkdf2_hmac("sha256", password_bytes, salt, kdf.iterations, 32)
    assert kdf.memory_mib is not None and kdf.parallelism is not None
    return hash_secret_raw(
        password_bytes,
        hashlib.sha256(salt).digest(),
        time_cost=kdf.iterations,
        memory_cost=kdf.memory_mib * 1024,
        parallelism=kdf.parallelism,
        hash_len=32,
        type=Type.ID,
    )


def _stretch_master_key(master_key: bytes) -> bytes:
    enc = HKDFExpand(algorithm=hashes.SHA256(), length=32, info=b"enc").derive(master_key)
    mac = HKDFExpand(algorithm=hashes.SHA256(), length=32, info=b"mac").derive(master_key)
    return enc + mac


def _load_private_key(der: bytes) -> rsa.RSAPrivateKey:
    key: Any
    try:
        key = serialization.load_der_private_key(der, password=None)
    except (ValueError, TypeError, InvalidKey):
        key = None
    if key is None:
        raise VaultwardenCryptoError("Private key is not valid PKCS8 DER")
    if not isinstance(key, rsa.RSAPrivateKey):
        raise VaultwardenCryptoError("Private key is not an RSA key")
    return key


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------


def _require(mapping: Mapping[str, Any], key: str, expected: type | tuple[type, ...]) -> Any:
    value = mapping.get(key)
    if not isinstance(value, expected):
        raise VaultwardenProtocolError(f"Response field {key!r} is missing or has the wrong type")
    return value


def _opt_str(mapping: Mapping[str, Any], key: str) -> str | None:
    value = mapping.get(key)
    if value is not None and not isinstance(value, str):
        raise VaultwardenProtocolError(f"Response field {key!r} has the wrong type")
    return value


def _opt_dict(mapping: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = mapping.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise VaultwardenProtocolError(f"Response field {key!r} has the wrong type")
    return value


def _opt_list(mapping: Mapping[str, Any], key: str, element: type) -> list[Any]:
    value = mapping.get(key)
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(entry, element) for entry in value):
        raise VaultwardenProtocolError(f"Response field {key!r} has the wrong type")
    return value


def _parse_kdf(prelogin: Mapping[str, Any]) -> _Kdf:
    kind = _require(prelogin, "kdf", int)
    iterations = _require(prelogin, "kdfIterations", int)
    if kind == KDF_PBKDF2:
        if not 1 <= iterations <= _MAX_PBKDF2_ITERATIONS:
            raise VaultwardenUnsupportedKdfError("PBKDF2 iteration count is out of range")
        return _Kdf(kind, iterations, None, None)
    if kind == KDF_ARGON2ID:
        memory = _require(prelogin, "kdfMemory", int)
        parallelism = _require(prelogin, "kdfParallelism", int)
        if (
            not 1 <= iterations <= _MAX_ARGON2_ITERATIONS
            or not 1 <= memory <= _MAX_ARGON2_MEMORY_MIB
            or not 1 <= parallelism <= _MAX_ARGON2_PARALLELISM
        ):
            raise VaultwardenUnsupportedKdfError("Argon2id parameters are out of range")
        return _Kdf(kind, iterations, memory, parallelism)
    raise VaultwardenUnsupportedKdfError(f"Unsupported KDF type {kind}")


def _parse_datetime(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        pass
    raise VaultwardenProtocolError("Unparseable timestamp in response")


def _uri_origin(uri: str) -> str | None:
    """Reduce a URI to ``scheme://host[:port]``; None when it has no usable host."""

    try:
        parts = urlsplit(uri)
        if parts.scheme and parts.hostname:
            host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
            return f"{parts.scheme}://{host}" + (f":{parts.port}" if parts.port else "")
        # Bitwarden also stores bare hosts such as "example.org/login".
        bare = urlsplit("//" + uri)
        if not bare.hostname:
            return None
        host = f"[{bare.hostname}]" if ":" in bare.hostname else bare.hostname
        return host + (f":{bare.port}" if bare.port else "")
    except ValueError:
        return None


def validated_base_url(base_url: str) -> tuple[str, str]:
    """Return ``(base_url, origin)``; error messages never echo the URL (it may hold secrets)."""

    parsed = True
    try:
        parts = urlsplit(base_url.strip())
        hostname = parts.hostname
        parts.port  # noqa: B018 - raises ValueError for an invalid port
    except ValueError:
        parsed = False
    if not parsed:
        raise VaultwardenConfigurationError("base_url is not a valid URL")
    if parts.scheme != "https" or not hostname:
        raise VaultwardenConfigurationError("base_url must be an absolute https URL")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise VaultwardenConfigurationError("base_url must not contain credentials")
    if parts.query or parts.fragment:
        raise VaultwardenConfigurationError("base_url must not contain a query or fragment")
    return base_url.strip().rstrip("/"), f"{parts.scheme}://{parts.netloc}"


@dataclass(frozen=True)
class VaultwardenEndpoints:
    """Base URLs of the identity, api and events services (each validated like a base URL)."""

    identity: str
    api: str
    events: str

    def __post_init__(self) -> None:
        for name in ("identity", "api", "events"):
            normalized, _ = validated_base_url(getattr(self, name))
            object.__setattr__(self, name, normalized)

    @property
    def origin(self) -> str:
        """Origin of the api service; the only part of the endpoints a repr may show."""

        return validated_base_url(self.api)[1]


def _is_tls_failure(error: BaseException) -> bool:
    """Whether a transport error was caused by a failed TLS handshake or verification."""

    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


# ---------------------------------------------------------------------------
# Cipher access. Every shape check happens here, inside the per-item boundary, so
# one malformed item only counts as unreadable.
# ---------------------------------------------------------------------------


def _cipher_key(snapshot: _Snapshot, cipher: Mapping[str, Any]) -> bytes:
    organization_id = _opt_str(cipher, "organizationId")
    if organization_id:
        parent = snapshot.org_keys.get(organization_id)
        if parent is None:
            raise VaultwardenCryptoError("Organization key unavailable")
    else:
        parent = snapshot.user_key
    wrapped = _opt_str(cipher, "key")
    if not wrapped:
        return parent
    item_key = decrypt_enc_string(wrapped, parent)
    if len(item_key) != 64:
        raise VaultwardenCryptoError("Item key must be 64 bytes")
    return item_key


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _may_view_passwords(cipher: Mapping[str, Any]) -> bool:
    # Fail closed: only an explicit ``viewPassword: true`` from the server permits it.
    return cipher.get("viewPassword") is True


def _may_add_items(collection: Mapping[str, Any]) -> bool:
    # Fail closed as above. An item whose password the account cannot read back is no use.
    return collection.get("readOnly") is False and collection.get("hidePasswords") is False


def _field_sources(cipher: Mapping[str, Any], key: bytes) -> dict[str, list[str | None]]:
    """Map field name to its encrypted value(s); only custom field names are decrypted."""

    sources: dict[str, list[str | None]] = {}

    def add(name: str, encrypted: str | None) -> None:
        if encrypted:
            sources.setdefault(name, []).append(encrypted)

    item_type = cipher.get("type")
    if item_type == _CIPHER_LOGIN:
        login = _opt_dict(cipher, "login")
        add("username", _opt_str(login, "username"))
        password = _opt_str(login, "password")
        totp = _opt_str(login, "totp")
        if _may_view_passwords(cipher):
            add("password", password)
            add("otp", totp)
    elif item_type == _CIPHER_SSH_KEY:
        ssh_key = _opt_dict(cipher, "sshKey")
        add("private_key", _opt_str(ssh_key, "privateKey"))
        add("public_key", _opt_str(ssh_key, "publicKey"))
    add("notes", _opt_str(cipher, "notes"))
    for custom in _opt_list(cipher, "fields", dict):
        encrypted_name = _opt_str(custom, "name")
        encrypted_value = _opt_str(custom, "value")
        field_type = custom.get("type")
        if not _is_int(field_type):
            raise VaultwardenProtocolError("Custom field type has the wrong type")
        if field_type not in _VALUE_FIELD_TYPES or not encrypted_name:
            continue
        name = _CUSTOM_FIELD_PREFIX + _decrypt_text(encrypted_name, key)
        sources.setdefault(name, []).append(encrypted_value)
    return sources


def _item_metadata(snapshot: _Snapshot, cipher: Mapping[str, Any]) -> VaultwardenItem:
    key = _cipher_key(snapshot, cipher)
    login = _opt_dict(cipher, "login")
    encrypted_uris = [
        encrypted
        for entry in _opt_list(login, "uris", dict)
        if (encrypted := _opt_str(entry, "uri"))
    ]
    if not encrypted_uris and (single := _opt_str(login, "uri")):
        encrypted_uris = [single]
    origins = [_uri_origin(_decrypt_text(uri, key)) for uri in encrypted_uris]
    item_type = cipher.get("type")
    if not _is_int(item_type) or item_type not in _ITEM_TYPE_NAMES:
        raise VaultwardenProtocolError("Unsupported cipher type")
    return VaultwardenItem(
        item_id=_require(cipher, "id", str),
        name=_decrypt_text(_require(cipher, "name", str), key),
        item_type=_ITEM_TYPE_NAMES[item_type],
        organization_id=_opt_str(cipher, "organizationId"),
        collection_ids=tuple(_opt_list(cipher, "collectionIds", str)),
        field_names=tuple(sorted(_field_sources(cipher, key))),
        uri_origins=tuple(dict.fromkeys(origin for origin in origins if origin)),
        revision_date=_parse_datetime(_opt_str(cipher, "revisionDate")),
        unreadable_uri=None in origins,
    )


# ---------------------------------------------------------------------------
# Cipher writing. Pure: builds request bodies, never talks to the server.
# ---------------------------------------------------------------------------


def _parent_key(snapshot: _Snapshot, organization_id: str | None) -> bytes:
    if not organization_id:
        return snapshot.user_key
    key = snapshot.org_keys.get(organization_id)
    if key is None:
        raise VaultwardenCryptoError("Organization key unavailable")
    return key


def _utc_now_text() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _new_cipher(
    item: VaultwardenNewItem, *, organization_id: str | None, key: bytes, mark: bytes
) -> dict[str, Any]:
    """The request body of a new item, encrypted directly with the user or organization key."""

    def enc(value: str | None) -> str | None:
        return encrypt_enc_string(value.encode(), key, mark=mark) if value else None

    allowed = {"notes"} | (set(_LOGIN_FIELDS) if item.item_type == "login" else set())
    if item.item_type not in {"login", "secure_note"} or not set(item.fields) <= allowed:
        raise VaultwardenFieldNotFoundError("The new item has a field its type does not have")
    cipher: dict[str, Any] = {
        "type": _CIPHER_LOGIN if item.item_type == "login" else _CIPHER_SECURE_NOTE,
        "organizationId": organization_id,
        "folderId": None,
        "name": enc(item.name),
        "notes": enc(item.fields.get("notes")),
        "favorite": False,
        "reprompt": 0,
        "fields": [],
    }
    if item.item_type == "secure_note":
        return {**cipher, "secureNote": {"type": 0}}
    uris = []
    if item.uri:
        checksum = base64.b64encode(hashlib.sha256(item.uri.encode()).digest()).decode()
        uris = [{"uri": enc(item.uri), "uriChecksum": enc(checksum), "match": None}]
    login = {name: enc(item.fields.get(name)) for name in _LOGIN_FIELDS}
    return {**cipher, "login": {**login, "totp": None, "uris": uris}}


def _stored_values(cipher: Mapping[str, Any], names: Sequence[str], key: bytes) -> dict[str, str]:
    """The current encrypted value of each named field; a field must exist exactly once."""

    sources = _field_sources(cipher, key)
    stored: dict[str, str] = {}
    for name in names:
        if name in _PASSWORD_PROTECTED_FIELDS and not _may_view_passwords(cipher):
            raise VaultwardenFieldNotPermittedError(f"Field {name!r} is not permitted")
        # A login without a user name, password or note yet can still get one.
        optional = name == "notes" or (
            cipher.get("type") == _CIPHER_LOGIN and name in _LOGIN_FIELDS
        )
        found: list[str | None] = []
        if optional or name.startswith(_CUSTOM_FIELD_PREFIX):
            found = sources.get(name, [None] if optional else [])
        if not found:
            raise VaultwardenFieldNotFoundError(f"The item has no field {name!r}")
        if len(found) > 1:
            raise VaultwardenAmbiguousFieldError(f"The item has several fields named {name!r}")
        stored[name] = found[0] or ""
    return stored


def _changed_cipher(
    cipher: Mapping[str, Any], changes: Mapping[str, str], *, key: bytes, mark: bytes
) -> dict[str, Any]:
    """The request body that sets ``changes`` and sends everything else back as it is."""

    stored = _stored_values(cipher, list(changes), key)
    body = {name: value for name, value in cipher.items() if name not in _RESPONSE_ONLY_FIELDS}
    body["lastKnownRevisionDate"] = _require(cipher, "revisionDate", str)
    login = dict(_opt_dict(cipher, "login"))
    custom_fields = [dict(entry) for entry in _opt_list(cipher, "fields", dict)]
    for name, value in changes.items():
        encrypted = encrypt_enc_string(value.encode(), key, mark=mark)
        if name == "notes":
            body["notes"] = encrypted
        elif name in _LOGIN_FIELDS:
            login[name] = encrypted
        else:
            wanted = name.removeprefix(_CUSTOM_FIELD_PREFIX)
            for entry in custom_fields:
                entry_name = _opt_str(entry, "name")
                if (
                    entry.get("type") in _VALUE_FIELD_TYPES
                    and entry_name
                    and _decrypt_text(entry_name, key) == wanted
                ):
                    entry["value"] = encrypted
    if stored.get("password"):
        now = _utc_now_text()
        # Like the official clients: the item keeps its last passwords.
        history = [{"password": stored["password"], "lastUsedDate": now}]
        body["passwordHistory"] = (history + _opt_list(cipher, "passwordHistory", dict))[
            :_PASSWORD_HISTORY_LENGTH
        ]
        login["passwordRevisionDate"] = now
    if login:
        body["login"] = login
    if custom_fields:
        body["fields"] = custom_fields
    return body


class VaultwardenClient:
    """Async Vaultwarden client. Create, ``await unlock()``, then read or write."""

    def __init__(
        self,
        *,
        endpoints: VaultwardenEndpoints,
        email: str,
        client_id: str,
        client_secret: str,
        master_password: str,
        device_identifier: str,
        device_name: str,
        http_client: httpx.AsyncClient | None = None,
        request_timeout: float = 30.0,
        ssl_context: ssl.SSLContext | None = None,
        max_stale: timedelta = timedelta(hours=24),
    ) -> None:
        """Create a locked client.

        Every endpoint must use ``https://``; ``http://`` is always a configuration error.
        Credentials in an endpoint are rejected. Without ``http_client`` the client builds its
        own; httpx then loads the CA bundle synchronously, so event-loop callers pass an
        ``ssl_context`` that was created in a thread.
        """

        self._endpoints = endpoints
        self._origin = endpoints.origin
        # Every read refuses a snapshot last verified longer ago than this, whatever the
        # caller's own re-check throttle says.
        self._max_stale = max_stale
        # Set by ``forget``; from then on nothing is published and every read is locked.
        self._closed = False
        self._email = email
        self._client_id = client_id
        self._client_secret = client_secret
        self._master_password: str | None = master_password
        self._device_identifier = device_identifier
        self._device_name = device_name
        self._owns_http = http_client is None
        if http_client is not None and ssl_context is not None:
            raise VaultwardenConfigurationError("Pass either http_client or ssl_context")
        self._http = http_client or httpx.AsyncClient(
            timeout=request_timeout, verify=True if ssl_context is None else ssl_context
        )
        self._snapshot: _Snapshot | None = None
        # Encrypted user and private key as the server returned them at unlock. Later token
        # responses must carry the same values, otherwise the published keys no longer match.
        self._wrapped_keys: tuple[str, str] | None = None
        self._stale = False
        # (error type, message) of the failure that made the snapshot unreadable.
        self._blocked: tuple[type[VaultwardenError], str] | None = None
        self._access_token: str | None = None
        self._token_expires_monotonic = 0.0
        # Set when the server answered 401 during the current refresh attempt. From then on
        # every failure of that attempt is an authentication failure, never an outage.
        self._rejected_in_attempt = False
        self._lock = asyncio.Lock()

    def __repr__(self) -> str:
        return f"VaultwardenClient(origin={self._origin!r}, unlocked={self.is_unlocked})"

    @property
    def is_unlocked(self) -> bool:
        return self._snapshot is not None

    def forget(self) -> None:
        """Drop every key, secret and token at once; the client stays locked for good."""

        self._closed = True
        self._reset_session()
        self._master_password = None
        self._client_secret = ""

    async def aclose(self) -> None:
        """Drop every key (see :meth:`forget`) and close the HTTP client."""

        self.forget()
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> VaultwardenClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    # -- public API ---------------------------------------------------------

    async def unlock(self) -> None:
        """Log in, decrypt the keys and load the first snapshot. Idempotent once unlocked.

        Nothing is published until every step succeeded; a failed unlock leaves the client
        locked and keeps the master password so that unlocking can be retried.
        """

        async with self._lock:
            if self._closed:
                raise VaultwardenLockedError("Vaultwarden client is closed")
            if self._snapshot is not None:
                return
            password = self._master_password
            if password is None:
                raise VaultwardenLockedError(
                    "Master password is no longer available; create a new client"
                )
            try:
                prelogin = await self._request(
                    "POST", "identity", "/accounts/prelogin", json={"email": self._email}
                )
                kdf = _parse_kdf(self._json(prelogin, "POST /identity/accounts/prelogin"))
                master_key = await asyncio.to_thread(_derive_master_key, password, self._email, kdf)
                token = await self._fetch_token()
                wrapped_user_key = _require(token, "Key", str)
                wrapped_private_key = _require(token, "PrivateKey", str)
                user_key = decrypt_enc_string(wrapped_user_key, _stretch_master_key(master_key))
                del master_key
                if len(user_key) != 64:
                    raise VaultwardenCryptoError("User key must be 64 bytes")
                private_key = _load_private_key(decrypt_enc_string(wrapped_private_key, user_key))
                self._wrapped_keys = (wrapped_user_key, wrapped_private_key)
                snapshot = await self._load_snapshot(user_key, private_key)
                if self._closed:
                    raise VaultwardenLockedError("Vaultwarden client was closed while unlocking")
            except BaseException:
                self._reset_session()
                raise
            self._snapshot = snapshot
            self._master_password = None
            self._blocked = None
            self._stale = False
            logger.info(
                "vaultwarden: unlocked",
                extra={
                    "extra_data": {
                        "items": len(snapshot.ciphers),
                        "unreadable_items": snapshot.unreadable_count,
                    }
                },
            )

    async def list_items(self) -> list[VaultwardenItem]:
        """Return item metadata (decrypted names, field names, URI origins), never values."""

        return self._items_of(self._require_readable())

    async def browse(self) -> tuple[list[VaultwardenItem], list[VaultwardenCollection]]:
        """Item metadata and collection names read from one snapshot, never values."""

        snapshot = self._require_readable()
        return self._items_of(snapshot), self._collections_of(snapshot)

    @staticmethod
    def _items_of(snapshot: _Snapshot) -> list[VaultwardenItem]:
        items = [
            _item_metadata(snapshot, cipher)
            for item_id, cipher in snapshot.ciphers.items()
            if item_id not in snapshot.unreadable
        ]
        return sorted(items, key=lambda item: (item.name.casefold(), item.item_id))

    async def list_collections(self) -> list[VaultwardenCollection]:
        """Return the collections whose name can be read, sorted by name.

        A collection without an ID or organization key, or whose name does not decrypt, is left
        out: its items keep their ``collection_ids``, only the name is unknown.
        """

        return self._collections_of(self._require_readable())

    @staticmethod
    def _collections_of(snapshot: _Snapshot) -> list[VaultwardenCollection]:
        collections: list[VaultwardenCollection] = []
        for entry in snapshot.collections:
            collection_id = _opt_str(entry, "id")
            organization_id = _opt_str(entry, "organizationId")
            encrypted_name = _opt_str(entry, "name")
            key = snapshot.org_keys.get(organization_id) if organization_id else None
            if not collection_id or not organization_id or not encrypted_name or key is None:
                continue
            try:
                name = _decrypt_text(encrypted_name, key)
            except VaultwardenCryptoError:
                continue
            collections.append(
                VaultwardenCollection(
                    collection_id, name, organization_id, writable=_may_add_items(entry)
                )
            )
        return sorted(collections, key=lambda item: (item.name.casefold(), item.collection_id))

    async def get_item(self, item_id: str) -> VaultwardenItem:
        """Return the metadata of one item from the snapshot, never values."""

        snapshot = self._require_readable()
        cipher = snapshot.ciphers.get(item_id)
        if cipher is None:
            raise VaultwardenItemNotFoundError(f"Item not found: {item_id}")
        if item_id in snapshot.unreadable:
            raise VaultwardenCryptoError(f"Item {item_id} cannot be decrypted")
        return _item_metadata(snapshot, cipher)

    async def resolve(self, item_id: str, field: str) -> str:
        """Decrypt one field. ``otp`` returns the current TOTP code, never the seed.

        A crypto failure on the item marks it unreadable: it disappears from
        :meth:`list_items`, is counted in :meth:`status`, and later reads fail too.
        """

        snapshot = self._require_readable()
        cipher = snapshot.ciphers.get(item_id)
        if cipher is None:
            raise VaultwardenItemNotFoundError(f"Item not found: {item_id}")
        if item_id in snapshot.unreadable:
            raise VaultwardenCryptoError(f"Item {item_id} cannot be decrypted")
        if field in _PASSWORD_PROTECTED_FIELDS and not _may_view_passwords(cipher):
            raise VaultwardenFieldNotPermittedError(
                f"Field {field!r} of item {item_id} is not permitted for this account"
            )
        failure: VaultwardenError | None = None
        value = ""
        try:
            item_key = _cipher_key(snapshot, cipher)
            candidates = _field_sources(cipher, item_key).get(field)
            if candidates is None:
                raise VaultwardenFieldNotFoundError(f"Item {item_id} has no field {field!r}")
            if len(candidates) > 1:
                raise VaultwardenAmbiguousFieldError(
                    f"Item {item_id} has several fields named {field!r}"
                )
            value = _decrypt_text(candidates[0], item_key) if candidates[0] else ""
        except (VaultwardenCryptoError, VaultwardenProtocolError) as exc:
            failure = exc
        if failure is not None:
            self._mark_unreadable(item_id, failure)
            error_type = type(failure) if isinstance(failure, VaultwardenCryptoError) else None
            raise (error_type or VaultwardenCryptoError)(
                f"Item {item_id} cannot be decrypted: {failure}"
            )
        if field != "otp":
            return value
        code: str | None = None
        with contextlib.suppress(CredentialAccessError, ValueError):
            code = generate_totp(totp_payload_from_uri(value))
        if code is None:
            raise VaultwardenTotpError(f"TOTP secret of item {item_id} cannot be used")
        return code

    async def report_viewed(self, views: Sequence[tuple[str, datetime]]) -> None:
        """Tell Vaultwarden that items were viewed (``Cipher_ClientViewed``).

        Vaultwarden records the events in the organization event log of each item's
        organization, with this client's device. Errors name the operation only, never an item.
        Never renews the access token (see below); without a valid one it raises
        :class:`VaultwardenAuthError`.
        """

        if self._snapshot is None:
            raise VaultwardenLockedError("Vaultwarden client is not unlocked")
        if not views:
            return
        events = [
            {
                "type": EVENT_CIPHER_CLIENT_VIEWED,
                "cipherId": item_id,
                "date": viewed_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            }
            for item_id, viewed_at in views
        ]
        operation = "POST /events/collect"
        # Only the token the resolve path already published is used. Renewing it also checks
        # the account keys, which is the refresh path's job; a report must not touch shared
        # state, so a missing, expired or rejected token just drops this report.
        token = self._access_token
        if token is None or time.monotonic() >= self._token_expires_monotonic:
            raise VaultwardenAuthError(f"{operation} has no valid access token")
        response = await self._request("POST", "events", "/collect", json=events, bearer=token)
        if response.status_code in (401, 403):
            raise VaultwardenAuthError(f"{operation} was rejected ({response.status_code})")
        if response.status_code not in (200, 204):
            raise VaultwardenProtocolError(f"{operation} returned {response.status_code}")

    def status(self) -> SnapshotStatus:
        """Describe the current snapshot without any network access."""

        return self._status(self._require_readable(), stale=self._stale)

    async def ensure_fresh(self, max_stale: timedelta) -> SnapshotStatus:
        """Re-sync when the account revision changed.

        When the re-sync fails because Vaultwarden is unreachable or answers with a server
        error, or because its response is malformed or cannot be decrypted, the current
        snapshot keeps being served while it was last verified within ``max_stale``; the
        returned status then has ``stale=True``. A failed re-sync never renews
        ``verified_at``. An older snapshot raises :class:`VaultwardenSnapshotExpiredError`.

        After :class:`VaultwardenSnapshotExpiredError` or :class:`VaultwardenAuthError` the
        snapshot is unreadable (reads raise the same error) until a later call reaches
        Vaultwarden and succeeds. A 403 is terminal. Once a 401 was seen during an attempt,
        any later failure of that attempt (renewal, retry, parsing, envelope validation,
        building the snapshot) is an auth failure, never an outage; the attempt recovers only
        when the whole refresh succeeds. A malformed token response is a failed re-sync; the client locks
        itself only when valid account keys differ from the published ones. Create a new
        client to unlock again.
        """

        async with self._lock:
            return await self._refresh(max_stale)

    async def _refresh(self, max_stale: timedelta) -> SnapshotStatus:
        """:meth:`ensure_fresh` for a caller that holds the lock."""

        if self._snapshot is None:
            raise VaultwardenLockedError("Vaultwarden client is not unlocked")
        snapshot = self._snapshot
        self._rejected_in_attempt = False
        failure: str | None = None
        try:
            revision = await self._fetch_revision()
            if self._closed:
                raise VaultwardenLockedError("Vaultwarden client was closed while refreshing")
            if revision == snapshot.revision:
                refreshed = replace(
                    snapshot,
                    verified_at=datetime.now(UTC),
                    verified_monotonic=time.monotonic(),
                )
            else:
                await self._renew_token()
                refreshed = await self._load_snapshot(
                    snapshot.user_key, self._private_key(snapshot), revision=revision
                )
                logger.info("vaultwarden: snapshot refreshed")
        except (
            VaultwardenUnavailableError,
            VaultwardenProtocolError,
            VaultwardenCryptoError,
        ) as exc:
            failure = type(exc).__name__
        except VaultwardenKeysChangedError:
            self._reset_session()
            raise
        except VaultwardenAuthError as exc:
            self._blocked = (type(exc), str(exc))
            raise
        except BaseException:
            # Cancellation or an unexpected error ends the attempt. Once the server has
            # rejected the token (401) the outcome is unknown, so the snapshot must not
            # be served as if nothing happened; this is the single owner of that rule.
            if self._rejected_in_attempt:
                denied = VaultwardenAuthError(
                    "Refresh was interrupted after the server rejected the access token (401)"
                )
                self._blocked = (type(denied), str(denied))
            raise
        if failure is not None:
            # Handled outside the except block so no error is kept as __context__.
            return self._failed_refresh(snapshot, max_stale, failure)
        if self._closed:
            raise VaultwardenLockedError("Vaultwarden client was closed while refreshing")
        self._snapshot = refreshed
        self._blocked = None
        self._stale = False
        return self._status(refreshed, stale=False)

    # -- writing ------------------------------------------------------------

    async def create_item(
        self,
        item: VaultwardenNewItem,
        *,
        request_id: str,
        requested_at: datetime,
        collection_id: str | None = None,
    ) -> VaultwardenItem:
        """Create ``item`` in a collection, or among the account's own items.

        A repeated call finds the item of the first one and sets the values it was given. Once
        an official client saved that item, nothing in it tells whose it was, so an item of
        the same name that was added after ``requested_at`` refuses the call.
        """

        async with self._lock:
            snapshot = await self._current_snapshot()
            organization_id = self._require_writable_collection(snapshot, collection_id)
            key = _parent_key(snapshot, organization_id)
            mark = _request_mark(key, request_id)

            def created(current: _Snapshot) -> str | None:
                return next(
                    (
                        item_id
                        for item_id, cipher in current.ciphers.items()
                        if _opt_str(cipher, "organizationId") == organization_id
                        and _has_mark(cipher.get("name"), mark)
                    ),
                    None,
                )

            earlier = created(snapshot)
            if earlier is not None:
                return await self._change(earlier, item.fields, request_id, expected=None)
            self._refuse_added_since(snapshot, item.name, organization_id, requested_at)
            cipher = _new_cipher(item, organization_id=organization_id, key=key, mark=mark)
            path, body = "/ciphers", cipher
            if collection_id is not None:
                path = "/ciphers/create"
                body = {"cipher": cipher, "collectionIds": [collection_id]}
            entry = await self._send("POST", path, body)
            if entry is None:
                item_id = await self._after_lost_answer(created)
                if item_id is None:
                    raise VaultwardenWriteUncertainError("The vault does not show the new item")
                assert self._snapshot is not None
                entry = self._snapshot.ciphers[item_id]
            return self._publish(entry)

    async def update_item(
        self,
        item_id: str,
        changes: Mapping[str, str],
        *,
        request_id: str,
        expected_revision: datetime | None,
    ) -> VaultwardenItem:
        """Set fields of an item, unless it changed since the caller saw ``expected_revision``.

        Without a revision nothing is replaced but what this request wrote itself.
        """

        async with self._lock:
            await self._current_snapshot()
            return await self._change(item_id, changes, request_id, expected=expected_revision)

    async def trash_item(self, item_id: str, *, expected_revision: datetime | None) -> None:
        """Move an item to the vault's trash; one that is already there stays there."""

        async with self._lock:
            await self._current_snapshot()
            entry = await self._read_item(item_id)
            if not entry.get("deletedDate"):
                self._require_revision(entry, expected_revision)
                permissions = _opt_dict(entry, "permissions")
                if permissions.get("delete", entry.get("edit")) is not True:
                    raise VaultwardenNotWritableError("The account may not delete this item")
                await self._send("PUT", f"/ciphers/{item_id}/delete", None)
                entry = await self._read_item_after_write(item_id)
                if not entry.get("deletedDate"):
                    raise VaultwardenWriteUncertainError("The vault does not show the change")
            snapshot = self._require_readable()
            remaining = {key: value for key, value in snapshot.ciphers.items() if key != item_id}
            self._snapshot = replace(
                snapshot,
                ciphers=remaining,
                unreadable=snapshot.unreadable - {item_id},
                revision="",
            )

    async def _change(
        self,
        item_id: str,
        changes: Mapping[str, str],
        request_id: str,
        *,
        expected: datetime | None,
    ) -> VaultwardenItem:
        entry = await self._read_item(item_id)
        if entry.get("deletedDate"):
            raise VaultwardenItemNotFoundError("The item is in the trash")
        snapshot = self._require_readable()
        mark = _request_mark(_parent_key(snapshot, _opt_str(entry, "organizationId")), request_id)

        def pending(cipher: Mapping[str, Any]) -> dict[str, str]:
            key = _cipher_key(snapshot, cipher)
            stored = _stored_values(cipher, list(changes), key)
            return {
                name: value
                for name, value in changes.items()
                if not stored[name] or _decrypt_text(stored[name], key) != value
            }

        remaining = pending(entry)
        stored = _stored_values(entry, list(changes), _cipher_key(snapshot, entry))
        if any(not _has_mark(stored[name], mark) for name in remaining):
            # Something this request did not write itself would be replaced.
            self._require_revision(entry, expected)
        # The whole item goes back to the server, so the account has to see all of it.
        if entry.get("edit") is not True or not _may_view_passwords(entry):
            raise VaultwardenNotWritableError("The account may not change this item")
        if remaining:
            body = _changed_cipher(entry, remaining, key=_cipher_key(snapshot, entry), mark=mark)
            answer = await self._send("PUT", f"/ciphers/{item_id}", body, item=entry)
            entry = answer or await self._read_item_after_write(item_id)
            if pending(entry):
                raise VaultwardenWriteUncertainError("The vault does not show the change")
        return self._publish(entry)

    async def _current_snapshot(self) -> _Snapshot:
        """The snapshot, verified with the vault just now: a write never starts from a stale one."""

        if (await self._refresh(self._max_stale)).stale:
            raise VaultwardenUnavailableError("The vault does not answer, so nothing was written")
        return self._require_readable()

    @staticmethod
    def _require_writable_collection(snapshot: _Snapshot, collection_id: str | None) -> str | None:
        """The organization of ``collection_id``; ``None`` for the account's own items."""

        if collection_id is None:
            return None
        for entry in snapshot.collections:
            if entry.get("id") == collection_id and _may_add_items(entry):
                return str(_require(entry, "organizationId", str))
        raise VaultwardenNotWritableError("The account may not add items to this collection")

    @staticmethod
    def _refuse_added_since(
        snapshot: _Snapshot, name: str, organization_id: str | None, since: datetime
    ) -> None:
        for item_id, cipher in snapshot.ciphers.items():
            added = _parse_datetime(_opt_str(cipher, "creationDate"))
            if (
                item_id not in snapshot.unreadable
                and added is not None
                and added >= since
                and _opt_str(cipher, "organizationId") == organization_id
                and _item_metadata(snapshot, cipher).name == name
            ):
                raise VaultwardenItemExistsError("An item of this name was added meanwhile")

    @staticmethod
    def _require_revision(entry: Mapping[str, Any], expected: datetime | None) -> None:
        if expected is None or _parse_datetime(_opt_str(entry, "revisionDate")) != expected:
            raise VaultwardenItemChangedError("The item changed in the vault")

    async def _read_item(self, item_id: str) -> dict[str, Any]:
        """One item as the vault holds it now, also when it is in the trash."""

        def parse(response: httpx.Response) -> dict[str, Any]:
            if response.status_code in (400, 404):
                raise VaultwardenItemNotFoundError(f"Item not found: {item_id}")
            return self._json(response, "GET /api/ciphers")

        return await self._authed("GET", f"/ciphers/{item_id}/details", parse)

    async def _read_item_after_write(self, item_id: str) -> dict[str, Any]:
        """The item after a write that may not have been answered."""

        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_WRITE_CHECK_TIMEOUT):
                for delay in (0.0, *_WRITE_CHECK_DELAYS):
                    await asyncio.sleep(delay)
                    with contextlib.suppress(VaultwardenUnavailableError, VaultwardenProtocolError):
                        return await self._read_item(item_id)
        raise VaultwardenWriteUncertainError("The vault stopped answering during the write")

    async def _after_lost_answer(self, find: Callable[[_Snapshot], str | None]) -> str | None:
        """What ``find`` sees in the vault after a write whose answer was lost."""

        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_WRITE_CHECK_TIMEOUT):
                for delay in _WRITE_CHECK_DELAYS:
                    await asyncio.sleep(delay)
                    with contextlib.suppress(VaultwardenUnavailableError):
                        return find(await self._current_snapshot())
        raise VaultwardenWriteUncertainError("The vault stopped answering during the write")

    async def _send(
        self, method: str, path: str, body: Any, *, item: Mapping[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """Send one write. ``None`` means that nobody knows yet whether the vault carried it out."""

        operation = f"{method} /api/ciphers"

        def parse(response: httpx.Response) -> tuple[int, dict[str, Any] | None]:
            if response.status_code != 200 or not response.content:
                return response.status_code, None
            return 200, self._json(response, operation)

        with contextlib.suppress(VaultwardenUnavailableError, VaultwardenProtocolError):
            status, entry = await self._authed(method, path, parse, json=body)
            if status not in (200, 204):
                # The vault answers a stale copy and a missing right with the same status.
                if item is not None:
                    current = await self._read_item(_require(item, "id", str))
                    self._require_revision(current, _parse_datetime(_opt_str(item, "revisionDate")))
                raise VaultwardenNotWritableError(f"{operation} was refused ({status})")
            return entry
        return None

    def _publish(self, entry: dict[str, Any]) -> VaultwardenItem:
        """Make a written item readable at once; the next check loads the vault again."""

        snapshot = self._require_readable()
        item = _item_metadata(snapshot, entry)
        self._snapshot = replace(
            snapshot,
            ciphers={**snapshot.ciphers, item.item_id: entry},
            unreadable=snapshot.unreadable - {item.item_id},
            revision="",
        )
        return item

    def _failed_refresh(
        self, snapshot: _Snapshot, max_stale: timedelta, failure: str
    ) -> SnapshotStatus:
        """Decide what a failed refresh attempt means: auth failure, stale, or expired."""

        if self._closed:
            raise VaultwardenLockedError("Vaultwarden client was closed while refreshing")
        if self._rejected_in_attempt:
            denied = VaultwardenAuthError(
                f"Refresh failed ({failure}) after the server rejected the access token (401)"
            )
            self._blocked = (type(denied), str(denied))
            raise denied
        if self._blocked is not None:
            self._raise_blocked()
        age = time.monotonic() - snapshot.verified_monotonic
        if age > max_stale.total_seconds():
            expired = VaultwardenSnapshotExpiredError(
                f"Re-sync failed ({failure}) and the snapshot is older than "
                f"{max_stale.total_seconds():.0f}s"
            )
            self._blocked = (type(expired), str(expired))
            raise expired
        logger.warning(
            "vaultwarden: re-sync failed, serving stale snapshot",
            extra={"extra_data": {"age_seconds": round(age), "error_class": failure}},
        )
        self._stale = True
        assert self._snapshot is not None
        return self._status(self._snapshot, stale=True)

    # -- state --------------------------------------------------------------

    def _reset_session(self) -> None:
        """Return to a clean locked state: no keys, no snapshot, no token."""

        self._snapshot = None
        self._wrapped_keys = None
        self._blocked = None
        self._stale = False
        self._access_token = None
        self._token_expires_monotonic = 0.0

    def _raise_blocked(self) -> None:
        assert self._blocked is not None
        error_type, message = self._blocked
        raise error_type(message) from None

    def _require_readable(self) -> _Snapshot:
        if self._closed or self._snapshot is None:
            raise VaultwardenLockedError("Vaultwarden client is not unlocked")
        if self._blocked is not None:
            self._raise_blocked()
        age = time.monotonic() - self._snapshot.verified_monotonic
        if age > self._max_stale.total_seconds():
            raise VaultwardenSnapshotExpiredError(
                f"The snapshot was last verified more than {self._max_stale.total_seconds():.0f}s ago"
            )
        return self._snapshot

    @staticmethod
    def _status(snapshot: _Snapshot, *, stale: bool) -> SnapshotStatus:
        return SnapshotStatus(
            unreadable_items=snapshot.unreadable_count,
            item_count=snapshot.item_count,
            collection_count=snapshot.collection_count,
            stale=stale,
            synced_at=snapshot.synced_at,
            verified_at=snapshot.verified_at,
            age=timedelta(seconds=time.monotonic() - snapshot.verified_monotonic),
        )

    def _mark_unreadable(self, item_id: str, error: VaultwardenError) -> None:
        # resolve() has no await between reading and writing the snapshot, so it is current.
        if self._snapshot is None:
            return
        self._snapshot = replace(self._snapshot, unreadable=self._snapshot.unreadable | {item_id})
        logger.warning(
            "vaultwarden: item became unreadable",
            extra={"extra_data": {"error_class": type(error).__name__}},
        )

    def _private_key(self, snapshot: _Snapshot) -> rsa.RSAPrivateKey:
        assert self._wrapped_keys is not None
        return _load_private_key(decrypt_enc_string(self._wrapped_keys[1], snapshot.user_key))

    # -- HTTP ---------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "Bitwarden-Client-Name": CLIENT_NAME,
            "Bitwarden-Client-Version": CLIENT_VERSION,
        }

    async def _request(
        self,
        method: str,
        service: str,
        path: str,
        *,
        json: Any = None,
        data: dict[str, str] | None = None,
        bearer: str | None = None,
    ) -> httpx.Response:
        headers = self._headers()
        if bearer is not None:
            headers["Authorization"] = f"Bearer {bearer}"
        base: str = getattr(self._endpoints, service)
        operation = f"{method} /{service}{path.split('?', 1)[0]}"
        failure: str | None = None
        tls_failure = False
        try:
            response = await self._http.request(
                method, base + path, headers=headers, json=json, data=data
            )
        except httpx.HTTPError as exc:
            # Only the class name is kept: httpx messages can contain the URL and request
            # details, and the exception must not be left in __cause__ or __context__.
            failure = type(exc).__name__
            tls_failure = _is_tls_failure(exc)
        if failure is not None:
            error_type = VaultwardenTlsError if tls_failure else VaultwardenUnavailableError
            raise error_type(f"{operation} failed: {failure}")
        if response.status_code == 429:
            raise VaultwardenRateLimitedError(f"{operation} returned 429")
        if response.status_code >= 500:
            raise VaultwardenUnavailableError(f"{operation} returned {response.status_code}")
        return response

    @staticmethod
    def _json(response: httpx.Response, operation: str) -> dict[str, Any]:
        if response.status_code != 200:
            raise VaultwardenProtocolError(f"{operation} returned {response.status_code}")
        body: Any = None
        valid = True
        try:
            body = response.json()
        except ValueError:
            valid = False
        if not valid:
            raise VaultwardenProtocolError(f"{operation} returned invalid JSON")
        if not isinstance(body, dict):
            raise VaultwardenProtocolError(f"{operation} did not return a JSON object")
        return body

    async def _fetch_token(self) -> dict[str, Any]:
        """Request an access token. The whole response is validated before it is used."""

        operation = "POST /identity/connect/token"
        response = await self._request(
            "POST",
            "identity",
            "/connect/token",
            data={
                "grant_type": "client_credentials",
                "scope": "api",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "deviceType": str(DEVICE_TYPE_LINUX_CLI),
                "deviceIdentifier": self._device_identifier,
                "deviceName": self._device_name,
            },
        )
        if response.status_code in (400, 401, 403):
            raise VaultwardenAuthError(f"{operation} was rejected ({response.status_code})")
        token = self._json(response, operation)
        access_token = _require(token, "access_token", str)
        if not _ACCESS_TOKEN_RE.fullmatch(access_token):
            raise VaultwardenProtocolError(f"{operation} returned an invalid access_token")
        expires_in = token.get("expires_in")
        if (
            not isinstance(expires_in, int)
            or isinstance(expires_in, bool)
            or not 1 <= expires_in <= _MAX_TOKEN_LIFETIME_SECONDS
        ):
            raise VaultwardenProtocolError(f"{operation} returned an invalid expires_in")
        # The user key is 64 bytes, so its ciphertext is exactly 80 bytes with PKCS7 padding.
        for name, size in (("Key", _USER_KEY_CIPHERTEXT_SIZE), ("PrivateKey", None)):
            if not _is_symmetric_enc_string(_require(token, name, str), ciphertext_size=size):
                raise VaultwardenProtocolError(f"{operation} returned an invalid {name}")
        if self._closed:
            raise VaultwardenLockedError("Vaultwarden client is closed")
        # Publish the token and its deadline together, only after everything validated.
        deadline = time.monotonic() + max(expires_in - 60, 0)
        self._access_token = access_token
        self._token_expires_monotonic = deadline
        return token

    async def _renew_token(self) -> None:
        """Get a new access token. Valid account keys that differ from the published ones
        mean the published key material no longer matches the account."""

        token = await self._fetch_token()
        if self._wrapped_keys != (token["Key"], token["PrivateKey"]):
            raise VaultwardenKeysChangedError(
                "Account keys changed on the server; create a new client and unlock again"
            )

    async def _authed_get(self, path: str, parse: Callable[[httpx.Response], _T]) -> _T:
        return await self._authed("GET", path, parse)

    async def _authed(
        self, method: str, path: str, parse: Callable[[httpx.Response], _T], *, json: Any = None
    ) -> _T:
        """Send a request with the bearer token and parse the response.

        A 403 is terminal. After a 401 the request is repeated once with a new token and
        ``_rejected_in_attempt`` is set, which makes every later failure of the surrounding
        refresh attempt an authentication failure (see :meth:`ensure_fresh`).
        """

        operation = f"{method} /api{path.split('?', 1)[0]}"
        if self._access_token is None or time.monotonic() >= self._token_expires_monotonic:
            await self._renew_token()
        assert self._access_token is not None
        response = await self._request(method, "api", path, json=json, bearer=self._access_token)
        if response.status_code == 401:
            self._rejected_in_attempt = True
            await self._renew_token()
            assert self._access_token is not None
            response = await self._request(
                method, "api", path, json=json, bearer=self._access_token
            )
        if response.status_code in (401, 403):
            raise VaultwardenAuthError(f"{operation} was rejected ({response.status_code})")
        return parse(response)

    async def _fetch_revision(self) -> str:
        return await self._authed_get("/accounts/revision-date", self._parse_revision)

    @staticmethod
    def _parse_revision(response: httpx.Response) -> str:
        text = response.text.strip()
        if response.status_code != 200 or not _ASCII_DIGITS_RE.fullmatch(text):
            raise VaultwardenProtocolError(
                f"GET /api/accounts/revision-date returned an unexpected response "
                f"({response.status_code})"
            )
        return text

    # -- snapshot -----------------------------------------------------------

    async def _load_snapshot(
        self, user_key: bytes, private_key: rsa.RSAPrivateKey, *, revision: str | None = None
    ) -> _Snapshot:
        if revision is None:
            # Read the revision before the sync so a concurrent change is noticed later.
            revision = await self._fetch_revision()
        sync = await self._authed_get(
            "/sync?excludeDomains=true", lambda response: self._json(response, "GET /api/sync")
        )
        profile = _require(sync, "profile", dict)
        org_keys: dict[str, bytes] = {}
        for org in _opt_list(profile, "organizations", dict):
            wrapped = _opt_str(org, "key")
            if not wrapped:
                continue
            org_key = _decrypt_rsa(wrapped, private_key)
            if len(org_key) != 64:
                raise VaultwardenCryptoError("Organization key must be 64 bytes")
            org_keys[_require(org, "id", str)] = org_key
        entries = _require(sync, "ciphers", list)
        now = datetime.now(UTC)
        candidate = _Snapshot(
            ciphers={},
            user_key=user_key,
            org_keys=org_keys,
            unreadable=frozenset(),
            unaddressable=0,
            collection_count=len(_opt_list(sync, "collections", dict)),
            collections=tuple(_opt_list(sync, "collections", dict)),
            revision=revision,
            synced_at=now,
            verified_at=now,
            verified_monotonic=time.monotonic(),
        )
        ciphers: dict[str, dict[str, Any]] = {}
        unreadable: set[str] = set()
        unreadable_classes: dict[str, int] = {}
        unaddressable = 0
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                unaddressable += 1
                logger.warning("vaultwarden: skipping item without a usable id")
                continue
            item_type = entry.get("type")
            if entry.get("deletedDate") or not (
                _is_int(item_type) and item_type in _ITEM_TYPE_NAMES
            ):
                continue
            ciphers[entry["id"]] = entry
            try:
                _item_metadata(candidate, entry)
            except (VaultwardenCryptoError, VaultwardenProtocolError) as exc:
                unreadable.add(entry["id"])
                name = type(exc).__name__
                unreadable_classes[name] = unreadable_classes.get(name, 0) + 1
        if unreadable:
            # Item IDs are locators of secrets: log the count and error classes only.
            logger.warning(
                "vaultwarden: skipping unreadable items",
                extra={
                    "extra_data": {"count": len(unreadable), "error_classes": unreadable_classes}
                },
            )
        return replace(
            candidate,
            ciphers=ciphers,
            unreadable=frozenset(unreadable),
            unaddressable=unaddressable,
        )
