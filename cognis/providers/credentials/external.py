"""External credential sources: where a linked credential row gets its value at use time."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from cognis.models.credential import SourceConfirmation
from cognis.providers.credentials.vaultwarden import VaultwardenClient, VaultwardenItem

BUILTIN_SOURCE = "builtin"
VAULTWARDEN_SOURCE = "vaultwarden"

_MAX_REF_VALUE_LENGTH = 256

# Credential kind a Vaultwarden item type is linked as. A login exposes username/password
# (and ``otp``); notes and SSH keys expose single text fields.
LINKED_KIND_BY_ITEM_TYPE = {
    "login": "username_password",
    "secure_note": "text",
    "ssh_key": "text",
}


@dataclass(frozen=True)
class ExternalItem:
    """Metadata of one item in an external source. Never carries a value."""

    connection_id: str
    item_id: str
    name: str
    item_type: str
    field_names: tuple[str, ...]
    uri_origins: tuple[str, ...]
    collection_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExternalCollection:
    """A collection of items in an external source: an ID and a name, never a value."""

    connection_id: str
    collection_id: str
    name: str


@dataclass(frozen=True)
class ExternalStore:
    """One enabled vault connection of a user, as a ``store`` argument names it."""

    connection_id: str
    name: str


@dataclass(frozen=True)
class ExternalLink:
    """A credential row that links one external item for a user.

    ``reusable`` is true only for an active, user-scoped row: requesting a link of the same
    item under its ID succeeds idempotently and only has to grant it.
    """

    credential_id: str
    reusable: bool


@dataclass(frozen=True)
class ExternalItemListing:
    """What an owner may browse: ``state`` is ``ok`` or why ``items`` is empty.

    ``items`` pairs each item with the link that already exists for it, if any.
    """

    state: str
    items: list[tuple[ExternalItem, ExternalLink | None]]
    collections: list[ExternalCollection] = field(default_factory=list)


# What this process knows about a connection: ``idle`` (no client), ``unlocking``, ``ready``,
# ``stale`` (serving an older snapshot) or ``error`` (``error_code`` says why).
CONNECTION_STATES = ("idle", "unlocking", "ready", "stale", "error")


@dataclass(frozen=True)
class ExternalConnectionHealth:
    """Secret-free state of one external connection: no item, owner or URL."""

    connection_id: str
    state: str
    error_code: str | None


class ExternalCredentialSource(Protocol):
    """Resolves values for credential rows linked to an external system.

    ``external_ref`` is the validated locator stored on the row. A connection belongs to one
    Cognis user: every operation takes the row's ``user_email`` and treats another user's
    connection as unknown. Implementations raise their own error types; they must never put a
    value into an error message.
    """

    async def resolve(
        self,
        external_ref: Mapping[str, Any],
        field: str,
        *,
        user_email: str,
        confirm: SourceConfirmation | None = None,
    ) -> str:
        """Return the value of ``field``. Reading is not a use: it reports nothing.

        The value may come from a snapshot the source confirmed a moment ago or, while the
        source is unreachable, earlier. With ``confirm`` the source is asked, once per instance,
        and ``ExternalSourceStaleError`` is raised when it cannot confirm.
        """
        ...

    def record_use(self, external_ref: Mapping[str, Any], *, user_email: str) -> None:
        """Report one use of the item to the source's access log. Never blocks or fails."""
        ...

    async def field_names(self, external_ref: Mapping[str, Any], *, user_email: str) -> list[str]:
        """Return the field names without network access (never values)."""
        ...

    async def connection_ids(self, *, user_email: str) -> list[str]:
        """Return the enabled connections that belong to ``user_email``."""
        ...

    async def browse(
        self, *, user_email: str, connection_id: str
    ) -> tuple[list[ExternalItem], list[ExternalCollection]]:
        """Return the items and the readable collections of one connection (never values).

        Both come from one acquisition and one snapshot. Raises
        ``UnknownExternalConnectionError`` for a missing, disabled or foreign connection,
        ``ExternalSourceStaleError`` or the source's own error type when it cannot give a
        current answer.
        """
        ...

    async def get_item(self, external_ref: Mapping[str, Any], *, user_email: str) -> ExternalItem:
        """Return the metadata of one item of the user's connection, from a current snapshot."""
        ...

    def health(self) -> list[ExternalConnectionHealth]:
        """Describe the connections this process holds, without network access or secrets."""
        ...


class UnknownExternalConnectionError(Exception):
    """The connection does not exist for this user: deleted, disabled or somebody else's.

    The message never says which, so a caller learns nothing about other users' connections.
    """


class ExternalSourceStaleError(Exception):
    """The source could not be re-verified and only serves an older snapshot."""


def validate_external_ref(source: str, external_ref: object) -> dict[str, str]:
    """Return a strictly validated copy of ``external_ref`` or raise ``ValueError``.

    Messages never echo the offending value.
    """

    if source != VAULTWARDEN_SOURCE:
        raise ValueError(f"Unknown credential source: {source!r}")
    if not isinstance(external_ref, Mapping):
        raise ValueError("external_ref must be an object")
    if set(external_ref) != {"connection_id", "item_id"}:
        raise ValueError("external_ref must have exactly connection_id and item_id")
    validated: dict[str, str] = {}
    for key in ("connection_id", "item_id"):
        value = external_ref[key]
        if (
            not isinstance(value, str)
            or not value
            or len(value) > _MAX_REF_VALUE_LENGTH
            or any(char.isspace() or not char.isprintable() for char in value)
        ):
            raise ValueError(f"external_ref.{key} must be a short string without whitespace")
        validated[key] = value
    return validated


def _external_item(connection_id: str, item: VaultwardenItem) -> ExternalItem:
    return ExternalItem(
        connection_id=connection_id,
        item_id=item.item_id,
        name=item.name,
        item_type=item.item_type,
        field_names=item.field_names,
        uri_origins=item.uri_origins,
        collection_ids=item.collection_ids,
    )


class ConnectionHandle(Protocol):
    """One live connection with its unlocked client."""

    @property
    def client(self) -> VaultwardenClient: ...


class VaultwardenConnectionDirectory(Protocol):
    """Where the source gets clients: it owns creation, validity, unlock and eviction."""

    async def acquire(
        self,
        connection_id: str,
        *,
        user_email: str,
        confirm: SourceConfirmation | None = None,
    ) -> ConnectionHandle:
        """The connection's unlocked client, re-verified against the vault.

        The check is throttled; each ``confirm`` instance gets one of its own.
        """
        ...

    async def peek(self, connection_id: str, *, user_email: str) -> VaultwardenClient:
        """The client of an already unlocked connection. Never creates, unlocks or syncs."""
        ...

    def record_view(self, connection_id: str, item_id: str, *, user_email: str) -> None:
        """Queue one access for the vault's event log; never blocks, builds or unlocks."""
        ...

    async def owned_connection_ids(self, user_email: str) -> list[str]: ...

    def health(self) -> list[ExternalConnectionHealth]: ...


class VaultwardenCredentialSource:
    """Resolves linked rows through the clients of a connection directory.

    The directory refuses another user's, a disabled and a deleted connection before any
    network access (``UnknownExternalConnectionError``). ``resolve`` and ``record_use`` are
    separate, so a check whether a value changed does not appear in the vault's log as if
    somebody had opened the item. Browsing refuses a stale snapshot; resolving serves it until
    the directory's ``max_stale`` unless the caller needs it confirmed.
    """

    def __init__(self, connections: VaultwardenConnectionDirectory) -> None:
        self._connections = connections

    async def resolve(
        self,
        external_ref: Mapping[str, Any],
        field: str,
        *,
        user_email: str,
        confirm: SourceConfirmation | None = None,
    ) -> str:
        validated = validate_external_ref(VAULTWARDEN_SOURCE, external_ref)
        handle = await self._connections.acquire(
            validated["connection_id"], user_email=user_email, confirm=confirm
        )
        if confirm is not None and handle.client.status().stale:
            raise ExternalSourceStaleError("Vaultwarden snapshot could not be re-verified")
        return await handle.client.resolve(validated["item_id"], field)

    def record_use(self, external_ref: Mapping[str, Any], *, user_email: str) -> None:
        validated = validate_external_ref(VAULTWARDEN_SOURCE, external_ref)
        self._connections.record_view(
            validated["connection_id"], validated["item_id"], user_email=user_email
        )

    async def field_names(self, external_ref: Mapping[str, Any], *, user_email: str) -> list[str]:
        validated = validate_external_ref(VAULTWARDEN_SOURCE, external_ref)
        client = await self._connections.peek(validated["connection_id"], user_email=user_email)
        return list((await client.get_item(validated["item_id"])).field_names)

    async def connection_ids(self, *, user_email: str) -> list[str]:
        return await self._connections.owned_connection_ids(user_email)

    async def _browsable_client(self, connection_id: str, user_email: str) -> VaultwardenClient:
        """The client after a freshness check; a stale snapshot is refused for browsing."""

        handle = await self._connections.acquire(connection_id, user_email=user_email)
        if handle.client.status().stale:
            raise ExternalSourceStaleError("Vaultwarden snapshot could not be re-verified")
        return handle.client

    async def browse(
        self, *, user_email: str, connection_id: str
    ) -> tuple[list[ExternalItem], list[ExternalCollection]]:
        client = await self._browsable_client(connection_id, user_email)
        items, collections = await client.browse()
        return (
            [_external_item(connection_id, item) for item in items],
            [
                ExternalCollection(connection_id, collection.collection_id, collection.name)
                for collection in collections
            ],
        )

    async def get_item(self, external_ref: Mapping[str, Any], *, user_email: str) -> ExternalItem:
        validated = validate_external_ref(VAULTWARDEN_SOURCE, external_ref)
        client = await self._browsable_client(validated["connection_id"], user_email)
        return _external_item(
            validated["connection_id"], await client.get_item(validated["item_id"])
        )

    def health(self) -> list[ExternalConnectionHealth]:
        return self._connections.health()
