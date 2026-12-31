"""Encrypted credential provider backed by the Cognis DB."""

from __future__ import annotations

import asyncio
import base64
import collections
import hashlib
import hmac
import logging
import os
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypeVar

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from prometheus_client import Counter, Histogram
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from cognis import json_codec as json
from cognis.core.credential_grants import remove_credential_grants
from cognis.logging import get_logger
from cognis.login_binding import LoginBinding, login_bindings
from cognis.models.agent import AgentDefinition
from cognis.models.config import ProviderHealth
from cognis.models.credential import (
    AUTH_CHALLENGE_CREDENTIAL_PREFIX,
    BITWARDEN_ACCOUNT_FIELDS,
    BITWARDEN_ACCOUNT_KIND,
    SUPPORTED_CREDENTIAL_KINDS,
    USER_ONLY_CREDENTIAL_KINDS,
    CredentialAccessError,
    CredentialBinding,
    CredentialRecord,
    CredentialResolution,
    SourceConfirmation,
    credential_state_error,
    credential_use_error,
    is_auth_challenge_answer,
    is_canonical_credential_id,
    reserved_credential_write_error,
)
from cognis.providers.credentials.external import (
    BUILTIN_SOURCE,
    VAULTWARDEN_SOURCE,
    ExternalCollection,
    ExternalConnectionChangedError,
    ExternalCredentialSource,
    ExternalItem,
    ExternalItemListing,
    ExternalLink,
    ExternalSourceStaleError,
    ExternalStore,
    ExternalValue,
    LinkedItem,
    ReadOnlyExternalConnectionError,
    UnknownExternalConnectionError,
    validate_external_ref,
    vault_identity,
)
from cognis.providers.credentials.totp import generate_totp
from cognis.providers.credentials.vaultwarden import (
    VaultwardenAmbiguousFieldError,
    VaultwardenError,
    VaultwardenFieldNotFoundError,
    VaultwardenFieldNotPermittedError,
    VaultwardenItemChangedError,
    VaultwardenItemExistsError,
    VaultwardenItemNotFoundError,
    VaultwardenNewItem,
    VaultwardenNotWritableError,
    VaultwardenWriteUncertainError,
)
from cognis.providers.credentials.vaultwarden_connection import error_code as vault_error_code
from cognis.store import credential_store_locks
from cognis.store.credential_store_operators import operator_modes as store_operator_modes
from cognis.store.models import CredentialRow, CredentialStoreConnectionRow

logger = get_logger(__name__)

_T = TypeVar("_T")

LINKED_RESOLUTIONS = Counter(
    "cognis_credential_source_resolutions_total",
    "Resolutions of credentials linked to an external source by outcome",
    labelnames=("source", "outcome"),
)
LINKED_RESOLVE_DURATION = Histogram(
    "cognis_credential_source_resolve_duration_seconds",
    "Duration of resolving a linked credential from its external source",
    labelnames=("source",),
)

_LINKABLE_METADATA_KEYS = ("domain", "origin")


def _as_utc(value: datetime | None) -> datetime | None:
    """Convert an aware timestamp to UTC; SQLite drops the offset, so store UTC wall time.

    Naive values are already read and written as UTC.
    """

    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(UTC)


def _aware(value: datetime | None) -> datetime | None:
    """A stored timestamp with its offset, which SQLite drops."""

    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


def _linked_connection_id(row: CredentialRow) -> str | None:
    """The connection a linked row points at; the item stays out of every record."""

    if row.source == BUILTIN_SOURCE or not isinstance(row.external_ref, dict):
        return None
    connection_id = row.external_ref.get("connection_id")
    return connection_id if isinstance(connection_id, str) else None


def _is_credential_id_conflict(error: IntegrityError) -> bool:
    """Whether ``error`` is a violation of ``uq_credentials_user_id`` (any other stays fatal)."""

    detail = str(error.orig)
    return "uq_credentials_user_id" in detail or (
        "credentials.user_email" in detail and "credentials.credential_id" in detail
    )


def _require_outer_transaction(session: Any) -> None:
    """Refuse a savepoint write outside a caller-owned transaction."""

    if not session.in_transaction():
        raise RuntimeError("Prepared credential writes need an active outer transaction")


_LINKED_ERROR_MESSAGES = {
    "credential_source_item_missing": "Credential source item is missing",
    "credential_field_not_found": "Credential field not found",
    "credential_field_not_allowed": "Credential field is not allowed by its source",
    "credential_source_unavailable": "Credential source is unavailable",
    "credential_source_stale": "Credential source could not be re-verified",
    "credential_source_not_allowed": "Credential source is not allowed for this user",
}


# Why a write to a vault did not happen. A person reads these in the request form, an agent in a
# tool result.
_VAULT_WRITE_ERRORS = {
    "vault_read_only": (
        "This vault connection is read-only. Its owner can allow changes in Settings, or change "
        "the item in the vault itself."
    ),
    "vault_connection_changed": (
        "The vault connection was switched to another server or account in the meantime, so "
        "nothing was changed. Deny this request; the agent can start again."
    ),
    "vault_write_refused": (
        "The vault refused the change, so nothing was saved. Its account may not have the right "
        "to change this item or collection, or the value is too long."
    ),
    "vault_item_changed": (
        "The item changed in the vault after this request was made, so nothing was saved."
    ),
    "vault_item_exists": (
        "An item with this name was added to the vault after this request was made, maybe by an "
        "earlier attempt. Nothing was saved now. Check that item: if it is the right one, deny this "
        "request and let the agent link it."
    ),
    "vault_item_field_missing": "The vault item does not have exactly one such field.",
    "vault_write_uncertain": (
        "The vault stopped answering during the write, so it may or may not have been saved. "
        "Sending it again is safe."
    ),
    "credential_source_item_missing": "The item is in the vault's trash or no longer exists.",
    "credential_source_not_allowed": "The vault connection is not available.",
    "credential_source_unavailable": (
        "The vault does not answer, so nothing was saved. Try again later."
    ),
}
# The first match decides, so an error comes before its base class.
_VAULT_WRITE_ERROR_CODES: tuple[tuple[type[Exception], str], ...] = (
    (ReadOnlyExternalConnectionError, "vault_read_only"),
    (UnknownExternalConnectionError, "credential_source_not_allowed"),
    (ExternalConnectionChangedError, "vault_connection_changed"),
    (VaultwardenItemNotFoundError, "credential_source_item_missing"),
    (VaultwardenItemChangedError, "vault_item_changed"),
    (VaultwardenItemExistsError, "vault_item_exists"),
    (VaultwardenNotWritableError, "vault_write_refused"),
    (VaultwardenFieldNotPermittedError, "vault_write_refused"),
    (VaultwardenFieldNotFoundError, "vault_item_field_missing"),
    (VaultwardenAmbiguousFieldError, "vault_item_field_missing"),
    (VaultwardenWriteUncertainError, "vault_write_uncertain"),
    (ExternalSourceStaleError, "credential_source_unavailable"),
    (VaultwardenError, "credential_source_unavailable"),
)


def _user_only_kind_error(credential_id: str) -> CredentialAccessError:
    return CredentialAccessError(
        "credential_kind_user_only",
        f"This credential kind is managed by the account owner only: {credential_id}",
        credential_id=credential_id,
    )


def _validate_bitwarden_account_write(
    *, credential_id: str, payload: Mapping[str, Any], scope: str, agent_id: str | None
) -> None:
    """A vault account is exactly four non-empty text fields, owned by the user, never an agent."""

    if scope != "user" or agent_id is not None:
        raise CredentialAccessError(
            "credential_invalid_scope",
            "A Bitwarden account credential is always user-scoped",
            credential_id=credential_id,
        )
    problems = [
        name
        for name in BITWARDEN_ACCOUNT_FIELDS
        if not isinstance(payload.get(name), str) or not payload[name].strip()
    ]
    extra = sorted(set(payload) - set(BITWARDEN_ACCOUNT_FIELDS))
    if problems or extra:
        raise CredentialAccessError(
            "credential_invalid_payload",
            "A Bitwarden account credential needs non-empty text fields: "
            + ", ".join(BITWARDEN_ACCOUNT_FIELDS),
            credential_id=credential_id,
        )


async def _store_names_using_credential(
    session: Any, *, user_email: str, credential_id: str
) -> list[str]:
    """Names of the user's vault connections that reference ``credential_id``."""

    result = await session.execute(
        select(CredentialStoreConnectionRow.name)
        .where(
            CredentialStoreConnectionRow.user_email == user_email,
            CredentialStoreConnectionRow.credential_id == credential_id,
        )
        .order_by(CredentialStoreConnectionRow.name)
    )
    return [str(name) for name in result.scalars().all()]


def _in_use_by_store_error(credential_id: str, names: list[str]) -> CredentialAccessError:
    return CredentialAccessError(
        "credential_in_use_by_store",
        f"Credential is used by credential store connections: {', '.join(names)}",
        credential_id=credential_id,
        hint="Delete or change those connections first.",
    )


async def _require_linkable_connection(
    session: Any, *, user_email: str, connection_id: Any, lock: bool
) -> None:
    """The connection must exist, belong to ``user_email`` and be enabled.

    ``lock`` first writes the connection row (see ``credential_store_locks``) so it cannot be
    deleted or disabled before the link row that references it is committed: deleting a
    connection locks the same row before it counts its links.
    """

    if lock and not await credential_store_locks.lock_connection(
        session, user_email=user_email, connection_id=str(connection_id)
    ):
        raise CredentialAccessError(
            "credential_source_not_allowed",
            "Credential source is not allowed for this user: vaultwarden",
        )
    query = select(CredentialStoreConnectionRow.enabled).where(
        CredentialStoreConnectionRow.user_email == user_email,
        CredentialStoreConnectionRow.connection_id == str(connection_id),
    )
    found = (await session.execute(query)).first()
    if found is None:
        raise CredentialAccessError(
            "credential_source_not_allowed",
            "Credential source is not allowed for this user: vaultwarden",
        )
    if not found[0]:
        raise CredentialAccessError(
            "credential_source_disabled",
            "The credential store connection is disabled",
        )


@dataclass(frozen=True)
class PreparedCredentialWrite:
    """A credential upsert whose payload is already encrypted."""

    credential_id: str
    user_email: str
    kind: str
    label: str
    encrypted_payload: bytes
    field_names: list[str]
    scope: str
    agent_id: str | None
    description: str | None
    metadata: dict[str, Any] | None
    status: str
    expires_at: datetime | None
    last_verified_at: datetime | None
    # Set only by the owner's own transport (REST); required to write a user-only kind.
    user_managed: bool = False
    # Insert only: an existing row, or one a concurrent writer inserts first, is refused.
    create_only: bool = False


@dataclass(frozen=True)
class PreparedExternalLink:
    """A validated link whose row only needs a session to be inserted."""

    credential_id: str
    user_email: str
    source: str
    external_ref: dict[str, Any]
    kind: str
    label: str
    description: str | None
    metadata: dict[str, str]
    scope: str
    agent_id: str | None
    encrypted_payload: bytes


class EncryptedDBCredentialsProvider:
    """Credential storage and resolution using AES-256-GCM."""

    def __init__(
        self,
        session_factory: async_sessionmaker[Any],
        key_path: str,
        *,
        external_sources: dict[str, ExternalCredentialSource] | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.external_sources: dict[str, ExternalCredentialSource] = (
            external_sources if external_sources is not None else {}
        )
        with open(key_path, "rb") as key_file:
            self.key = base64.urlsafe_b64decode(key_file.read())

    def register_external_source(self, name: str, source: ExternalCredentialSource) -> None:
        """Make ``source`` answer for rows linked to ``name``; the source needs this provider
        to read its own account credentials, so it cannot be passed to the constructor."""

        self.external_sources[name] = source

    def _encrypt_payload(self, payload: dict[str, Any]) -> bytes:
        nonce = os.urandom(12)
        cipher = AESGCM(self.key)
        plaintext = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        return nonce + cipher.encrypt(nonce, plaintext, None)

    def _decrypt_payload(self, data: bytes) -> dict[str, Any]:
        nonce, ciphertext = data[:12], data[12:]
        cipher = AESGCM(self.key)
        plaintext = cipher.decrypt(nonce, ciphertext, None)
        payload = json.loads(plaintext.decode("utf-8"))
        return payload if isinstance(payload, dict) else {}

    def _field_names_from_payload(self, payload: dict[str, Any]) -> list[str]:
        return sorted(str(key) for key in payload)

    def _safe_field_names(self, row: CredentialRow) -> list[str]:
        if row.source != BUILTIN_SOURCE:
            return []
        try:
            return self._field_names_from_payload(self._decrypt_payload(row.encrypted_payload))
        except Exception:
            logger.warning(
                "credential: field-name extraction failed",
                extra={
                    "extra_data": {"credential_id": row.credential_id, "user_email": row.user_email}
                },
                exc_info=True,
            )
            return []

    async def list_credentials(self, user_email: str) -> list[CredentialRecord]:
        return await self._list(user_email)

    async def list_credentials_for_agent(
        self, user_email: str, agent: AgentDefinition
    ) -> list[CredentialRecord]:
        """List what ``agent`` may use: granted rows in its scope.

        Rows are filtered before any linked field names are looked up, so a source is never
        asked about a credential the agent cannot see.
        """

        allowed = set(agent.permissions.allowed_credentials if agent.permissions else [])

        def visible(row: CredentialRow) -> bool:
            return (
                row.kind not in USER_ONLY_CREDENTIAL_KINDS
                and row.credential_id in allowed
                and (row.scope != "agent" or row.agent_id == agent.agent_id)
            )

        return await self._list(user_email, visible)

    async def _list(
        self, user_email: str, visible: Callable[[CredentialRow], bool] | None = None
    ) -> list[CredentialRecord]:
        async with self.session_factory() as session:
            result = await session.execute(
                select(CredentialRow)
                .where(CredentialRow.user_email == user_email)
                .order_by(CredentialRow.label, CredentialRow.credential_id)
            )
            records = [
                (
                    self._row_to_record(row, field_names=self._safe_field_names(row)),
                    row.external_ref,
                )
                for row in result.scalars().all()
                if not is_auth_challenge_answer(row.credential_id, row.metadata_json)
                and (visible is None or visible(row))
            ]
        return [await self._with_linked_field_names(record, ref) for record, ref in records]

    async def list_external_items(
        self,
        user_email: str,
        *,
        query: str | None = None,
        connection_id: str | None = None,
        source: str = VAULTWARDEN_SOURCE,
    ) -> ExternalItemListing:
        """List the external items ``user_email`` may link, with the credential linked to each.

        Metadata only. Without a connection of the user the state is ``no_vault_connection``;
        a source that cannot give a current answer is ``source_unavailable`` or
        ``source_stale``. Items of another user's connection are never read.
        """

        handler = self.external_sources.get(source)
        owned = await handler.connection_ids(user_email=user_email) if handler is not None else []
        if not owned or (connection_id is not None and connection_id not in owned):
            return ExternalItemListing("no_vault_connection", [])
        assert handler is not None
        state = "ok"
        items: list[ExternalItem] = []
        collections: list[ExternalCollection] = []
        try:
            for current in [connection_id] if connection_id is not None else owned:
                current_items, current_collections = await handler.browse(
                    user_email=user_email, connection_id=current
                )
                items.extend(current_items)
                collections.extend(current_collections)
        except ExternalSourceStaleError:
            state = "source_stale"
        except UnknownExternalConnectionError:
            # Deleted or disabled since the caller looked: the same answer as no connection.
            state = "no_vault_connection"
        except VaultwardenError:
            state = "source_unavailable"
        if state != "ok":
            return ExternalItemListing(state, [])
        needle = (query or "").strip().casefold()
        if needle:
            items = [item for item in items if needle in item.name.casefold()]
        links = await self._external_links(user_email, source)
        return ExternalItemListing(
            "ok",
            [(item, links.get((item.connection_id, item.item_id))) for item in items],
            collections,
        )

    async def resolve_store(self, user_email: str, store: str) -> ExternalStore:
        """The user's enabled connection a ``store`` argument names.

        ``store`` is a connection ID or name; ``vault`` also names the only enabled connection.
        An unknown, foreign or disabled store is the same ``store_not_found``, so the answer
        never tells whether a connection exists. Several connections and ``vault`` is
        ``store_ambiguous``, which lists the user's own connection names and IDs.
        """

        async with self.session_factory() as session:
            rows = (
                await session.execute(
                    select(
                        CredentialStoreConnectionRow.connection_id,
                        CredentialStoreConnectionRow.name,
                        CredentialStoreConnectionRow.enabled,
                        CredentialStoreConnectionRow.read_only,
                        CredentialStoreConnectionRow.new_items_collection_id,
                        CredentialStoreConnectionRow.server,
                        CredentialStoreConnectionRow.base_url,
                        CredentialRow.row_id,
                        CredentialRow.version,
                    )
                    .join(
                        CredentialRow,
                        (CredentialRow.user_email == CredentialStoreConnectionRow.user_email)
                        & (
                            CredentialRow.credential_id
                            == CredentialStoreConnectionRow.credential_id
                        ),
                    )
                    .where(CredentialStoreConnectionRow.user_email == user_email)
                    .order_by(CredentialStoreConnectionRow.name)
                )
            ).all()
        stores = [
            ExternalStore(
                str(connection_id),
                str(name),
                read_only=bool(read_only),
                new_items_collection_id=collection_id,
                vault=vault_identity(*account),
            )
            for connection_id, name, enabled, read_only, collection_id, *account in rows
            if enabled
        ]
        total = len(rows)
        if store == "vault":
            # A reserved alias, resolved before names (a connection named "vault" stays
            # reachable by its ID). It needs exactly one connection of the user, enabled; a
            # disabled sibling makes it ambiguous, and a single disabled connection is none.
            if total == 1 and len(stores) == 1:
                return stores[0]
            if total > 1 and stores:
                listed = ", ".join(f"{found.name} ({found.connection_id})" for found in stores)
                raise CredentialAccessError(
                    "store_ambiguous", f"Several vault connections exist; name one: {listed}"
                )
            raise CredentialAccessError("store_not_found", "No such credential store")
        for matches in (
            [found for found in stores if found.connection_id == store],
            [found for found in stores if found.name == store],
        ):
            if matches:
                return matches[0]
        raise CredentialAccessError("store_not_found", "No such credential store")

    async def operator_modes(self, user_email: str, agent_id: str) -> dict[str, str]:
        """The agent's operator mode per connection of the user; empty for a plain agent."""

        async with self.session_factory() as session:
            return await store_operator_modes(session, user_email=user_email, agent_id=agent_id)

    async def external_link(
        self, user_email: str, *, connection_id: str, item_id: str, source: str = VAULTWARDEN_SOURCE
    ) -> ExternalLink | None:
        """The credential of ``user_email`` that already stands for one external item."""

        return (await self._external_links(user_email, source)).get((connection_id, item_id))

    async def _external_links(
        self, user_email: str, source: str
    ) -> dict[tuple[str, str], ExternalLink]:
        """The link per ``(connection_id, item_id)``; a reusable row wins over any other."""

        async with self.session_factory() as session:
            result = await session.execute(
                select(
                    CredentialRow.credential_id,
                    CredentialRow.external_ref,
                    CredentialRow.status,
                    CredentialRow.scope,
                    CredentialRow.agent_id,
                )
                .where(CredentialRow.user_email == user_email, CredentialRow.source == source)
                .order_by(CredentialRow.credential_id)
            )
            rows = result.all()
        links: dict[tuple[str, str], ExternalLink] = {}
        for credential_id, external_ref, status, scope, agent_id in rows:
            if not isinstance(external_ref, Mapping):
                continue
            locator = (str(external_ref.get("connection_id")), str(external_ref.get("item_id")))
            link = ExternalLink(
                credential_id, reusable=status == "active" and scope == "user" and agent_id is None
            )
            current = links.get(locator)
            if current is None or (link.reusable and not current.reusable):
                links[locator] = link
        return links

    async def describe_external_item(
        self,
        user_email: str,
        external_ref: Mapping[str, Any],
        *,
        source: str = VAULTWARDEN_SOURCE,
        allow_stale: bool = False,
    ) -> ExternalItem:
        """Return the metadata of one external item of ``user_email``'s connection.

        ``allow_stale`` accepts the older snapshot values are resolved from during an outage.

        Raises ``CredentialAccessError`` (``credential_source_not_allowed``,
        ``credential_source_item_missing``, ``credential_source_stale`` or
        ``credential_source_unavailable``); the error never carries the locator.
        """

        code: str | None = None
        item: ExternalItem | None = None
        try:
            handler = self.external_sources.get(source)
            if handler is None:
                code = "credential_source_unavailable"
            else:
                item = await handler.get_item(
                    validate_external_ref(source, external_ref),
                    user_email=user_email,
                    allow_stale=allow_stale,
                )
        except UnknownExternalConnectionError:
            # Deleted, disabled or somebody else's: the answer must not tell which.
            code = "credential_source_not_allowed"
        except VaultwardenItemNotFoundError:
            code = "credential_source_item_missing"
        except ExternalSourceStaleError:
            code = "credential_source_stale"
        except (VaultwardenError, ValueError):
            code = "credential_source_unavailable"
        # Raised outside the except blocks so the chain holds nothing about the item.
        if code is not None or item is None:
            code = code or "credential_source_unavailable"
            raise CredentialAccessError(code, f"{_LINKED_ERROR_MESSAGES[code]}: {source}")
        return item

    async def linked_item(self, credential_id: str, user_email: str) -> LinkedItem | None:
        """The vault item a credential of the user stands for; ``None`` when Cognis keeps it."""

        async with self.session_factory() as session:
            row = (
                await session.execute(
                    select(CredentialRow).where(
                        CredentialRow.user_email == user_email,
                        CredentialRow.credential_id == credential_id,
                        CredentialRow.source != BUILTIN_SOURCE,
                    )
                )
            ).scalar_one_or_none()
        if row is None or not isinstance(row.external_ref, Mapping):
            return None
        return LinkedItem(
            label=row.label,
            kind=row.kind,
            external_ref=validate_external_ref(row.source, row.external_ref),
        )

    async def create_external_item(
        self,
        user_email: str,
        item: VaultwardenNewItem,
        *,
        connection_id: str,
        vault: str,
        collection_id: str | None,
        request_id: str,
        requested_at: datetime,
    ) -> ExternalItem:
        """Create an item in the user's vault. Repeating a request does not create a second one.

        Like the other two writes it raises ``CredentialAccessError`` with a code of
        ``_VAULT_WRITE_ERRORS``, and nothing of it can be part of a database transaction.
        """

        return await self._write_external(
            lambda source: source.create_item(
                item,
                user_email=user_email,
                connection_id=connection_id,
                vault=vault,
                collection_id=collection_id,
                request_id=request_id,
                requested_at=requested_at,
            )
        )

    async def update_external_item(
        self,
        user_email: str,
        external_ref: Mapping[str, Any],
        changes: Mapping[str, str],
        *,
        vault: str,
        request_id: str,
        expected_revision: datetime | None,
    ) -> ExternalItem:
        """Set fields of an item that is still the one of ``expected_revision``."""

        return await self._write_external(
            lambda source: source.update_item(
                external_ref,
                changes,
                user_email=user_email,
                vault=vault,
                request_id=request_id,
                expected_revision=expected_revision,
            )
        )

    async def trash_external_item(
        self,
        user_email: str,
        external_ref: Mapping[str, Any],
        *,
        vault: str,
        expected_revision: datetime | None,
    ) -> None:
        """Move an item that is still the one of ``expected_revision`` to the vault's trash."""

        await self._write_external(
            lambda source: source.trash_item(
                external_ref,
                user_email=user_email,
                vault=vault,
                expected_revision=expected_revision,
            )
        )

    async def _write_external(
        self, write: Callable[[ExternalCredentialSource], Awaitable[_T]]
    ) -> _T:
        source = self.external_sources.get(VAULTWARDEN_SOURCE)
        code = "credential_source_unavailable"
        if source is not None:
            try:
                return await write(source)
            except tuple(error for error, _ in _VAULT_WRITE_ERROR_CODES) as exc:
                code = next(
                    known for error, known in _VAULT_WRITE_ERROR_CODES if isinstance(exc, error)
                )
                error_class = type(exc).__name__
            logger.warning(
                "credential: vault write failed",
                extra={"extra_data": {"code": code, "error_class": error_class}},
            )
        # Raised outside the except block so the chain holds nothing about the item.
        raise CredentialAccessError(code, _VAULT_WRITE_ERRORS[code])

    async def require_vault_in(
        self, session: Any, user_email: str, connection_id: str, vault: str
    ) -> None:
        """Refuse to record a write when the connection no longer opens the vault that has it.

        Locks the connection first, so call it before the transaction locks a credential.
        """

        account = None
        if await credential_store_locks.lock_connection(
            session, user_email=user_email, connection_id=connection_id
        ):
            account = (
                await session.execute(
                    select(
                        CredentialStoreConnectionRow.server,
                        CredentialStoreConnectionRow.base_url,
                        CredentialRow.row_id,
                        CredentialRow.version,
                    )
                    .join(
                        CredentialRow,
                        (CredentialRow.user_email == CredentialStoreConnectionRow.user_email)
                        & (
                            CredentialRow.credential_id
                            == CredentialStoreConnectionRow.credential_id
                        ),
                    )
                    .where(CredentialStoreConnectionRow.connection_id == connection_id)
                )
            ).one()
        if account is None or vault_identity(*account) != vault:
            raise CredentialAccessError(
                "vault_connection_changed",
                "The vault has the new value, but its connection was deleted or switched to another "
                "server or account meanwhile, so the credential was not saved.",
            )

    async def credentials_of_item_in(
        self, session: Any, user_email: str, external_ref: Mapping[str, Any]
    ) -> list[str]:
        """The IDs of every credential of the user that stands for one vault item, sorted.

        Two connections to one server reach the same item. A restored copy of a vault on another
        server repeats its item IDs, but those are other items.
        """

        connections = await session.execute(
            select(
                CredentialStoreConnectionRow.connection_id,
                CredentialStoreConnectionRow.server,
                CredentialStoreConnectionRow.base_url,
            ).where(CredentialStoreConnectionRow.user_email == user_email)
        )
        servers = {connection_id: server for connection_id, *server in connections}
        rows = await session.execute(
            select(CredentialRow.credential_id, CredentialRow.external_ref)
            .where(
                CredentialRow.user_email == user_email, CredentialRow.source == VAULTWARDEN_SOURCE
            )
            .order_by(CredentialRow.credential_id)
        )
        server = servers.get(external_ref["connection_id"])
        return [
            credential_id
            for credential_id, ref in rows
            if ref["item_id"] == external_ref["item_id"]
            and servers.get(ref["connection_id"]) == server
        ]

    async def renew_linked_credential_in(
        self,
        session: Any,
        credential_id: str,
        user_email: str,
        external_ref: Mapping[str, Any],
        *,
        revision: datetime | None,
    ) -> CredentialRecord:
        """Record that the item of a link got a new value; a revoked link works again.

        Runs in the caller's transaction, after the vault stored the value. ``revision`` is the
        state of the item that has it. Every credential of the item keeps it, so no replica
        serves one of them from an older copy while the vault does not answer.
        """

        row: CredentialRow | None = None
        for sibling_id in await self.credentials_of_item_in(session, user_email, external_ref):
            if await credential_store_locks.lock_credential(
                session, user_email=user_email, credential_id=sibling_id
            ):
                sibling = await self._locked_row(session, sibling_id, user_email)
                known = _aware(sibling.last_verified_at)
                # Two writes can commit here in another order than the vault took them.
                if revision is not None and (known is None or known < revision):
                    sibling.last_verified_at = _as_utc(revision)
                row = sibling if sibling_id == credential_id else row
        if row is None or row.external_ref != dict(external_ref):
            raise CredentialAccessError(
                "credential_not_found",
                "The vault has the new value, but the credential was deleted meanwhile.",
                credential_id=credential_id,
            )
        row.status = "active"
        row.revoked_at = None
        row.version = int(row.version or 0) + 1
        await session.flush()
        await session.refresh(row)
        return self._row_to_record(row)

    async def credential_exists(self, credential_id: str, user_email: str) -> bool:
        """Existence check only: no decryption and no source lookup."""

        async with self.session_factory() as session:
            result = await session.execute(
                select(CredentialRow.row_id).where(
                    CredentialRow.user_email == user_email,
                    CredentialRow.credential_id == credential_id,
                )
            )
            return result.first() is not None

    async def get_credential(self, credential_id: str, user_email: str) -> CredentialRecord | None:
        async with self.session_factory() as session:
            result = await session.execute(
                select(CredentialRow).where(
                    CredentialRow.user_email == user_email,
                    CredentialRow.credential_id == credential_id,
                )
            )
            row = result.scalar_one_or_none()
            if row is None:
                return None
            record = self._row_to_record(row, field_names=self._safe_field_names(row))
            external_ref = row.external_ref
        return await self._with_linked_field_names(record, external_ref)

    async def site_bindings(self, record: CredentialRecord) -> list[LoginBinding]:
        """The sites the values of ``record`` may be sent to; empty when it names none.

        A linked credential belongs to every website its vault item lists now, not only to the
        first one, which the link row keeps. The row counts when the item lists nothing any
        more. Raises ``CredentialAccessError`` when the item cannot be read and
        ``UnreadableSiteError`` when it names only sites no page could be compared with.
        """

        if record.source == BUILTIN_SOURCE:
            return login_bindings(record.metadata)
        async with self.session_factory() as session:
            external_ref = (
                await session.execute(
                    select(CredentialRow.external_ref).where(
                        CredentialRow.user_email == record.user_email,
                        CredentialRow.credential_id == record.credential_id,
                    )
                )
            ).scalar_one_or_none()
        item = await self.describe_external_item(
            record.user_email, external_ref or {}, source=record.source, allow_stale=True
        )
        return login_bindings(record.metadata, item.websites)

    async def _with_linked_field_names(
        self, record: CredentialRecord, external_ref: Mapping[str, Any] | None
    ) -> CredentialRecord:
        """Fill a linked record's field names from the source snapshot (no network, no values)."""

        if record.source == BUILTIN_SOURCE:
            return record
        failure: str | None = None
        names: list[str] = []
        source = self.external_sources.get(record.source)
        try:
            if source is None:
                failure = "UnknownSource"
            else:
                names = await source.field_names(
                    validate_external_ref(record.source, external_ref),
                    user_email=record.user_email,
                )
        except (
            VaultwardenError,
            UnknownExternalConnectionError,
            ValueError,
        ) as exc:
            failure = type(exc).__name__
        if failure is not None:
            logger.warning(
                "credential: linked field-name lookup failed",
                extra={
                    "extra_data": {
                        "credential_id": record.credential_id,
                        "user_email": record.user_email,
                        "source": record.source,
                        "error_class": failure,
                    }
                },
            )
            return record
        return record.model_copy(update={"field_names": sorted(names)})

    def prepare_credential_write(
        self,
        *,
        credential_id: str,
        user_email: str,
        kind: str,
        label: str,
        payload: dict[str, Any],
        scope: str = "user",
        agent_id: str | None = None,
        description: str | None = None,
        metadata: dict[str, Any] | None = None,
        status: str = "active",
        expires_at: datetime | None = None,
        last_verified_at: datetime | None = None,
        user_managed: bool = False,
        create_only: bool = False,
    ) -> PreparedCredentialWrite:
        """Encrypt a credential outside any transaction so the write only needs a session.

        Ordinary writes never touch the auth-challenge namespace; a reserved ID
        or marking metadata raises ``ValueError``.

        A user-only kind (``bitwarden_account``) is written only with ``user_managed=True``,
        which only the owner's REST transport sets; every agent-driven write refuses it.
        """
        reserved = reserved_credential_write_error(credential_id, metadata)
        if reserved is not None:
            raise ValueError(reserved)
        if kind in USER_ONLY_CREDENTIAL_KINDS:
            if not user_managed:
                raise _user_only_kind_error(credential_id)
            _validate_bitwarden_account_write(
                credential_id=credential_id, payload=payload, scope=scope, agent_id=agent_id
            )
        return self._prepared_write(
            credential_id=credential_id,
            user_email=user_email,
            kind=kind,
            label=label,
            payload=payload,
            scope=scope,
            agent_id=agent_id,
            description=description,
            metadata=metadata,
            status=status,
            expires_at=expires_at,
            last_verified_at=last_verified_at,
            user_managed=user_managed,
            create_only=create_only,
        )

    def prepare_auth_challenge_response_write(
        self,
        *,
        notification_id: str,
        user_email: str,
        value: str,
        idempotency_key: str | None,
        expires_at: datetime,
    ) -> PreparedCredentialWrite:
        """Encrypt the answer to one auth challenge; the only writer of that namespace."""
        return self._prepared_write(
            credential_id=f"{AUTH_CHALLENGE_CREDENTIAL_PREFIX}{notification_id}",
            user_email=user_email,
            kind="text",
            label=f"Challenge response {notification_id}",
            payload={"value": value},
            description="Ephemeral auth challenge response",
            metadata={
                "notification_id": notification_id,
                "ephemeral": True,
                **({"idempotency_key": idempotency_key} if idempotency_key else {}),
            },
            expires_at=expires_at,
        )

    def _prepared_write(
        self,
        *,
        credential_id: str,
        user_email: str,
        kind: str,
        label: str,
        payload: dict[str, Any],
        scope: str = "user",
        agent_id: str | None = None,
        description: str | None = None,
        metadata: dict[str, Any] | None = None,
        status: str = "active",
        expires_at: datetime | None = None,
        last_verified_at: datetime | None = None,
        user_managed: bool = False,
        create_only: bool = False,
    ) -> PreparedCredentialWrite:
        return PreparedCredentialWrite(
            credential_id=credential_id,
            user_email=user_email,
            kind=kind,
            label=label,
            encrypted_payload=self._encrypt_payload(payload),
            field_names=self._field_names_from_payload(payload),
            scope=scope,
            agent_id=agent_id,
            description=description,
            metadata=metadata,
            status=status,
            expires_at=_as_utc(expires_at),
            last_verified_at=_as_utc(last_verified_at),
            user_managed=user_managed,
            create_only=create_only,
        )

    async def upsert_prepared_credential(
        self, session: Any, prepared: PreparedCredentialWrite
    ) -> CredentialRecord:
        """Upsert inside the caller's transaction; the caller owns commit and rollback.

        The session must already be in a transaction: the insert runs in a savepoint, which on
        SQLite would otherwise release into a commit of its own.
        """
        _require_outer_transaction(session)

        async def locked_row() -> CredentialRow | None:
            result = await session.execute(
                select(CredentialRow)
                .where(
                    CredentialRow.user_email == prepared.user_email,
                    CredentialRow.credential_id == prepared.credential_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            found: CredentialRow | None = result.scalar_one_or_none()
            return found

        row = await locked_row()
        if row is None:
            if prepared.kind in USER_ONLY_CREDENTIAL_KINDS:
                # On SQLite a deferred transaction begins only at its first write, and releasing
                # the insert savepoint below would otherwise commit the account ahead of the
                # grant cleanup. This no-op write matches no row, so on PostgreSQL it takes no
                # lock and the credential-before-agents order is kept.
                await credential_store_locks.lock_credential(
                    session,
                    user_email=prepared.user_email,
                    credential_id=prepared.credential_id,
                )
            new_row = CredentialRow(
                row_id=f"credrow_{uuid.uuid4().hex[:12]}",
                credential_id=prepared.credential_id,
                user_email=prepared.user_email,
                scope=prepared.scope,
                agent_id=prepared.agent_id,
                kind=prepared.kind,
                label=prepared.label,
                description=prepared.description,
                metadata_json=prepared.metadata or {},
                encrypted_payload=prepared.encrypted_payload,
                version=1,
                status=prepared.status,
                expires_at=prepared.expires_at,
                last_verified_at=prepared.last_verified_at,
            )
            try:
                # A savepoint keeps the caller's transaction usable after a lost unique race.
                async with session.begin_nested():
                    session.add(new_row)
                    await session.flush()
            except IntegrityError as exc:
                if not _is_credential_id_conflict(exc):
                    raise
                # A concurrent writer of the same ID won: apply the existing-row rules to it.
                row = await locked_row()
                if row is None:
                    raise
            else:
                if prepared.kind in USER_ONLY_CREDENTIAL_KINDS:
                    # A grant left from a deleted credential with the same ID must not survive
                    # onto a user-only one; agents are locked after the credential row.
                    await remove_credential_grants(
                        session,
                        owner_email=prepared.user_email,
                        credential_ids={prepared.credential_id},
                    )
                await session.refresh(new_row)
                return self._row_to_record(new_row, field_names=prepared.field_names)
        if prepared.create_only:
            # Found up front or inserted by a concurrent writer: either way not ours to change.
            raise CredentialAccessError(
                "credential_not_allowed",
                f"Credential not allowed for agent: {prepared.credential_id}",
                credential_id=prepared.credential_id,
            )
        if row.source != BUILTIN_SOURCE:
            raise CredentialAccessError(
                "credential_externally_managed",
                f"Credential is managed by an external source: {prepared.credential_id}",
                credential_id=prepared.credential_id,
                hint="Change the value in the external source, or delete the link.",
            )
        if row.kind in USER_ONLY_CREDENTIAL_KINDS and not prepared.user_managed:
            raise _user_only_kind_error(prepared.credential_id)
        if (row.kind in USER_ONLY_CREDENTIAL_KINDS) != (
            prepared.kind in USER_ONLY_CREDENTIAL_KINDS
        ):
            # Never convert into or out of a vault account: the owner deletes the credential
            # and creates a new one, so a connection never points at a changed kind.
            raise CredentialAccessError(
                "credential_kind_change_not_allowed",
                f"The kind of a Bitwarden account credential cannot change: {prepared.credential_id}",
                credential_id=prepared.credential_id,
                hint="Delete the credential and create a new one.",
            )
        idempotency_key = (prepared.metadata or {}).get("idempotency_key")
        if (
            isinstance(idempotency_key, str)
            and (row.metadata_json or {}).get("idempotency_key") == idempotency_key
        ):
            return self._row_to_record(row, field_names=self._safe_field_names(row))
        row.scope = prepared.scope
        row.agent_id = prepared.agent_id
        row.kind = prepared.kind
        row.label = prepared.label
        row.description = prepared.description
        row.metadata_json = prepared.metadata or {}
        row.encrypted_payload = prepared.encrypted_payload
        row.version = int(row.version or 0) + 1
        row.status = prepared.status
        row.expires_at = prepared.expires_at
        row.last_verified_at = prepared.last_verified_at
        if prepared.status != "revoked":
            row.revoked_at = None
        await session.flush()
        await session.refresh(row)
        return self._row_to_record(row, field_names=prepared.field_names)

    async def upsert_credential(
        self,
        *,
        credential_id: str,
        user_email: str,
        kind: str,
        label: str,
        payload: dict[str, Any],
        scope: str = "user",
        agent_id: str | None = None,
        description: str | None = None,
        metadata: dict[str, Any] | None = None,
        status: str = "active",
        expires_at: datetime | None = None,
        last_verified_at: datetime | None = None,
        user_managed: bool = False,
        create_only: bool = False,
    ) -> CredentialRecord:
        prepared = self.prepare_credential_write(
            credential_id=credential_id,
            user_email=user_email,
            kind=kind,
            label=label,
            payload=payload,
            scope=scope,
            agent_id=agent_id,
            description=description,
            metadata=metadata,
            status=status,
            expires_at=expires_at,
            last_verified_at=last_verified_at,
            user_managed=user_managed,
            create_only=create_only,
        )
        return await self.store_prepared_credential(prepared)

    async def store_prepared_credential(
        self, prepared: PreparedCredentialWrite
    ) -> CredentialRecord:
        """Upsert a prepared write in its own transaction."""
        async with self.session_factory() as session, session.begin():
            return await self.upsert_prepared_credential(session, prepared)

    def prepare_external_link(
        self,
        *,
        credential_id: str,
        user_email: str,
        source: str,
        external_ref: Mapping[str, Any],
        kind: str,
        label: str,
        description: str | None = None,
        metadata: dict[str, Any] | None = None,
        scope: str = "user",
        agent_id: str | None = None,
    ) -> PreparedExternalLink:
        """Validate a link outside any transaction so the write only needs a session.

        Never contacts the source: the caller checks that the external item exists.
        """

        if source == BUILTIN_SOURCE:
            raise ValueError("A linked credential needs an external source")
        if not is_canonical_credential_id(credential_id):
            raise CredentialAccessError(
                "credential_invalid_id",
                "Credential ID must not contain '.' or have leading or trailing whitespace or "
                "control characters",
            )
        if kind not in SUPPORTED_CREDENTIAL_KINDS or kind in USER_ONLY_CREDENTIAL_KINDS:
            raise ValueError(f"Unsupported credential kind: {kind}")
        if scope not in {"user", "agent"} or (scope == "agent") != (agent_id is not None):
            raise ValueError("Agent-scoped credentials need an agent_id, user-scoped ones none")
        # Linked rows keep their locator out of anything the model can read.
        if metadata is not None and (
            set(metadata) - set(_LINKABLE_METADATA_KEYS)
            or not all(isinstance(value, str) for value in metadata.values())
        ):
            raise CredentialAccessError(
                "credential_invalid_metadata",
                "Linked credential metadata may only hold string values for: "
                + ", ".join(_LINKABLE_METADATA_KEYS),
                credential_id=credential_id,
            )
        validated_ref = validate_external_ref(source, external_ref)
        if source not in self.external_sources:
            raise CredentialAccessError(
                "credential_source_unavailable",
                f"Credential source is not configured: {source}",
                credential_id=credential_id,
            )
        # Whose connection it is, and whether it is enabled, is checked where the link is
        # written: ``link_prepared_credential`` under the connection row lock.
        return PreparedExternalLink(
            credential_id=credential_id,
            user_email=user_email,
            source=source,
            external_ref=validated_ref,
            kind=kind,
            label=label,
            description=description,
            metadata=dict(metadata or {}),
            scope=scope,
            agent_id=agent_id,
            encrypted_payload=self._encrypt_payload({}),
        )

    async def require_store_connection(self, user_email: str, connection_id: str) -> None:
        """Refuse a link to a connection that is not the user's own enabled one.

        An early answer for callers that validate before their transaction;
        ``link_prepared_credential`` checks again under a lock.
        """

        async with self.session_factory() as session:
            await _require_linkable_connection(
                session, user_email=user_email, connection_id=connection_id, lock=False
            )

    async def link_prepared_credential(
        self, session: Any, prepared: PreparedExternalLink
    ) -> CredentialRecord:
        """Insert the link in the caller's transaction; the caller owns commit and rollback.

        Never overwrites an existing credential. An identical active link of the same user
        scope succeeds (a retried approval must still reach its grant); anything else under the
        ID is ``credential_already_exists``. The returned record carries no field names. The
        session must already be in a transaction (see ``upsert_prepared_credential``).
        """
        _require_outer_transaction(session)
        if prepared.source == VAULTWARDEN_SOURCE:
            await _require_linkable_connection(
                session,
                user_email=prepared.user_email,
                connection_id=prepared.external_ref.get("connection_id"),
                lock=True,
            )

        already_exists = CredentialAccessError(
            "credential_already_exists",
            f"Credential already exists: {prepared.credential_id}",
            credential_id=prepared.credential_id,
        )

        def same_link(existing: CredentialRow) -> bool:
            return (
                existing.source == prepared.source
                and existing.status == "active"
                and existing.scope == prepared.scope
                and existing.agent_id == prepared.agent_id
                and isinstance(existing.external_ref, Mapping)
                and dict(existing.external_ref) == prepared.external_ref
            )

        async def read_existing() -> CredentialRow | None:
            result = await session.execute(
                select(CredentialRow)
                .where(
                    CredentialRow.user_email == prepared.user_email,
                    CredentialRow.credential_id == prepared.credential_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            found: CredentialRow | None = result.scalar_one_or_none()
            return found

        existing = await read_existing()
        if existing is not None:
            if not same_link(existing):
                raise already_exists
            return self._row_to_record(existing)
        row = CredentialRow(
            row_id=f"credrow_{uuid.uuid4().hex[:12]}",
            credential_id=prepared.credential_id,
            user_email=prepared.user_email,
            scope=prepared.scope,
            agent_id=prepared.agent_id,
            kind=prepared.kind,
            label=prepared.label,
            description=prepared.description,
            metadata_json=dict(prepared.metadata),
            encrypted_payload=prepared.encrypted_payload,
            source=prepared.source,
            external_ref=prepared.external_ref,
            version=1,
            status="active",
        )
        duplicate = False
        failure_class: str | None = None
        try:
            # A savepoint keeps the caller's transaction usable after a lost unique race.
            async with session.begin_nested():
                session.add(row)
                await session.flush()
        except IntegrityError as exc:
            duplicate = _is_credential_id_conflict(exc)
            failure_class = type(exc).__name__
        if failure_class is None:
            await session.refresh(row)
            return self._row_to_record(row)
        if duplicate:
            # A concurrent writer of the same ID won the unique constraint: it may be this link.
            winner = await read_existing()
            if winner is not None and same_link(winner):
                return self._row_to_record(winner)
            raise already_exists
        # Neither the driver message nor the parameters (they hold the locator) are kept.
        logger.warning(
            "credential: linking failed",
            extra={
                "extra_data": {
                    "credential_id": prepared.credential_id,
                    "error_class": failure_class,
                }
            },
        )
        raise CredentialAccessError(
            "credential_link_failed",
            "Linking the credential failed",
            credential_id=prepared.credential_id,
        )

    async def link_external_credential(
        self,
        *,
        credential_id: str,
        user_email: str,
        source: str,
        external_ref: Mapping[str, Any],
        kind: str,
        label: str,
        description: str | None = None,
        metadata: dict[str, Any] | None = None,
        scope: str = "user",
        agent_id: str | None = None,
    ) -> CredentialRecord:
        """Create a row whose value is resolved from ``source`` at use time.

        Never overwrites an existing credential and never contacts the source: the caller
        checks that the external item exists.
        """

        prepared = self.prepare_external_link(
            credential_id=credential_id,
            user_email=user_email,
            source=source,
            external_ref=external_ref,
            kind=kind,
            label=label,
            description=description,
            metadata=metadata,
            scope=scope,
            agent_id=agent_id,
        )
        async with self.session_factory() as session, session.begin():
            record = await self.link_prepared_credential(session, prepared)
        return await self._with_linked_field_names(record, prepared.external_ref)

    async def revoke_credential(self, credential_id: str, user_email: str) -> bool:
        async with self.session_factory() as session, session.begin():
            return await self.revoke_credential_in(session, credential_id, user_email)

    async def revoke_credential_in(self, session: Any, credential_id: str, user_email: str) -> bool:
        """``revoke_credential`` in the caller's transaction; the caller owns commit and rollback."""

        # First statement is the row write: a connection created meanwhile either sees the
        # revoked status or makes this revoke see the connection.
        if not await credential_store_locks.lock_credential(
            session, user_email=user_email, credential_id=credential_id
        ):
            return False
        names = await _store_names_using_credential(
            session, user_email=user_email, credential_id=credential_id
        )
        if names:
            raise _in_use_by_store_error(credential_id, names)
        row = await self._locked_row(session, credential_id, user_email)
        row.status = "revoked"
        row.revoked_at = datetime.now(UTC)
        row.version = int(row.version or 0) + 1
        await session.flush()
        return True

    async def update_credential_details_in(
        self,
        session: Any,
        credential_id: str,
        user_email: str,
        *,
        label: str,
        description: str | None,
        metadata: dict[str, Any],
    ) -> CredentialRecord:
        """Replace the details of an existing credential in the caller's transaction.

        The value, the kind and the version stay, so nothing that uses the credential notices.
        The caller has locked the row. The returned record carries no field names.
        """

        row = await self._locked_row(session, credential_id, user_email)
        row.label = label
        row.description = description
        row.metadata_json = metadata
        await session.flush()
        await session.refresh(row)
        return self._row_to_record(row)

    async def read_locked_credential(
        self, session: Any, credential_id: str, user_email: str
    ) -> CredentialRecord | None:
        """Lock a credential in the caller's transaction and read it, without field names."""

        if not await credential_store_locks.lock_credential(
            session, user_email=user_email, credential_id=credential_id
        ):
            return None
        return self._row_to_record(await self._locked_row(session, credential_id, user_email))

    @staticmethod
    async def _locked_row(session: Any, credential_id: str, user_email: str) -> CredentialRow:
        result = await session.execute(
            select(CredentialRow)
            .where(
                CredentialRow.user_email == user_email,
                CredentialRow.credential_id == credential_id,
            )
            .execution_options(populate_existing=True)
        )
        row: CredentialRow = result.scalar_one()
        return row

    async def create_credential_in_transaction(
        self,
        session: Any,
        *,
        credential_id: str,
        user_email: str,
        agent_id: str,
        label: str,
        payload: dict[str, Any],
        metadata: dict[str, Any],
    ) -> CredentialRow:
        """Stage a new agent-scoped token alongside its owner's atomic state change."""
        reserved = reserved_credential_write_error(credential_id, metadata)
        if reserved is not None:
            raise ValueError(reserved)
        row = CredentialRow(
            row_id=f"credrow_{uuid.uuid4().hex[:12]}",
            credential_id=credential_id,
            user_email=user_email,
            scope="agent",
            agent_id=agent_id,
            kind="token",
            label=label,
            metadata_json=metadata,
            encrypted_payload=self._encrypt_payload(payload),
            version=1,
            status="active",
        )
        session.add(row)
        await session.flush()
        return row

    async def delete_credential(self, credential_id: str, user_email: str) -> bool:
        """Delete a credential and its grants; ``credential_in_use_by_store`` while in use.

        The owner's agents lose the ID from their allowlists in the same transaction, so a
        later credential under the same ID is not usable by an agent that allowed the old one.
        Other owners' agents name IDs in their own stores and stay unchanged.
        """

        async with self.session_factory() as session, session.begin():
            return await self.delete_credential_in(session, credential_id, user_email)

    async def delete_credential_in(self, session: Any, credential_id: str, user_email: str) -> bool:
        """``delete_credential`` in the caller's transaction; the caller owns commit and rollback."""

        # First statement is the row write (see ``credential_store_locks``): a connection
        # being created for this credential is either committed before the check below or
        # finds the credential gone.
        if not await credential_store_locks.lock_credential(
            session, user_email=user_email, credential_id=credential_id
        ):
            return False
        names = await _store_names_using_credential(
            session, user_email=user_email, credential_id=credential_id
        )
        if names:
            raise _in_use_by_store_error(credential_id, names)
        result = await session.execute(
            delete(CredentialRow).where(
                CredentialRow.user_email == user_email,
                CredentialRow.credential_id == credential_id,
            )
        )
        deleted = bool(getattr(result, "rowcount", 0))
        if deleted:
            # Lock order credential -> agents (sorted), as in every grant transaction.
            await remove_credential_grants(
                session, owner_email=user_email, credential_ids={credential_id}
            )
        return deleted

    async def read_owner_credential(
        self, user_email: str, credential_id: str, kind: str = BITWARDEN_ACCOUNT_KIND
    ) -> dict[str, Any]:
        """Decrypt a credential for the owner's own runtime (the vault connection manager).

        There is no agent context here and no agent path reaches it: it checks only that the
        credential belongs to ``user_email``, has ``kind`` and is usable.
        """

        async with self.session_factory() as session:
            row = (
                await session.execute(
                    select(CredentialRow).where(
                        CredentialRow.user_email == user_email,
                        CredentialRow.credential_id == credential_id,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise CredentialAccessError(
                    "credential_not_found",
                    f"Credential not found: {credential_id}",
                    credential_id=credential_id,
                )
            if row.kind != kind or row.source != BUILTIN_SOURCE:
                raise CredentialAccessError(
                    "credential_kind_mismatch",
                    f"Credential is not of kind {kind}: {credential_id}",
                    credential_id=credential_id,
                )
            if row.status != "active":
                raise CredentialAccessError(
                    "credential_inactive",
                    f"Credential is not active: {credential_id}",
                    credential_id=credential_id,
                )
            return self._decrypt_payload(row.encrypted_payload)

    async def resolve_ref(
        self,
        ref: str,
        *,
        agent: AgentDefinition,
        user_email: str,
        record_use: bool = True,
        confirm: SourceConfirmation | None = None,
    ) -> CredentialResolution:
        """The value ``agent`` may use for ``ref``.

        With ``record_use=False`` the read of a linked item is not reported to its vault; the
        caller reports it with ``record_use`` once the value is really handed over. With
        ``confirm`` the source of a linked item must confirm the value.
        """

        _, field, row = await self._agent_row(ref, agent=agent, user_email=user_email)
        return await self._row_value(
            row,
            field,
            user_email=user_email,
            agent_id=agent.agent_id,
            record_use=record_use,
            confirm=confirm,
        )

    async def authorize_ref(
        self, ref: str, *, agent: AgentDefinition, user_email: str
    ) -> CredentialBinding:
        """Check that ``agent`` may use ``ref`` now, without reading the value."""

        credential_id, _, row = await self._agent_row(ref, agent=agent, user_email=user_email)
        return CredentialBinding(
            credential_id=credential_id,
            source=row.source,
            version=row.version,
            instance_id=row.row_id,
        )

    async def resolve_owner_value(
        self,
        credential_id: str,
        field: str,
        *,
        user_email: str,
        confirm: SourceConfirmation | None = None,
    ) -> CredentialResolution:
        """A value of the owner's own configuration, where no agent is involved.

        For values the owner put into a configuration of theirs (an MCP server). Not for an
        agent's call: nothing here checks a grant, so the caller has checked whose configuration
        this is. The same state rules apply as everywhere. A user-only kind is refused, and so
        is an agent-scoped credential, because such a configuration serves every agent. The read
        is not reported to a vault; the caller calls ``record_use`` after the handover. With
        ``confirm`` the source of a linked item must confirm the value.
        """

        async with self.session_factory() as session:
            row = (
                await session.execute(
                    select(CredentialRow).where(
                        CredentialRow.user_email == user_email,
                        CredentialRow.credential_id == credential_id,
                    )
                )
            ).scalar_one_or_none()
        if row is None:
            raise CredentialAccessError(
                "credential_not_found",
                f"Credential not found: {credential_id}",
                credential_id=credential_id,
            )
        if row.kind in USER_ONLY_CREDENTIAL_KINDS or credential_id.startswith(
            AUTH_CHALLENGE_CREDENTIAL_PREFIX
        ):
            raise _user_only_kind_error(credential_id)
        if row.scope == "agent":
            raise CredentialAccessError(
                "credential_agent_scoped",
                f"Credential belongs to one agent: {credential_id}",
                credential_id=credential_id,
            )
        refusal = credential_state_error(row, credential_id=credential_id)
        if refusal is not None:
            raise refusal
        return await self._row_value(
            row, field, user_email=user_email, agent_id=None, record_use=False, confirm=confirm
        )

    def record_use(self, resolution: CredentialResolution, *, user_email: str) -> None:
        """Report that a value read earlier was handed over; built-in credentials have no log."""

        if resolution.linked_source is None or resolution.linked_ref is None:
            return
        handler = self.external_sources.get(resolution.linked_source)
        if handler is not None:
            handler.record_use(resolution.linked_ref, user_email=user_email)

    def fingerprint(self, purpose: str, parts: Sequence[str]) -> str:
        """A keyed digest that tells whether values changed and says nothing else about them.

        The key is derived from the credential key, so a stored fingerprint cannot be checked
        against guessed values without it.
        """

        key = hmac.new(self.key, b"cognis value fingerprint v1", hashlib.sha256).digest()
        message = json.dumps([purpose, *parts], separators=(",", ":")).encode("utf-8")
        return hmac.new(key, message, hashlib.sha256).hexdigest()

    async def _agent_row(
        self, ref: str, *, agent: AgentDefinition, user_email: str
    ) -> tuple[str, str | None, CredentialRow]:
        """The stored row ``ref`` names, if ``agent`` may use it now."""

        if not ref.startswith("$credential:"):
            raise ValueError("Invalid credential ref")
        raw = ref[len("$credential:") :]
        credential_id, field = raw, None
        if "." in raw:
            credential_id, field = raw.split(".", 1)
        if not credential_id:
            raise ValueError("Credential ref is missing credential_id")
        allowed = set(agent.permissions.allowed_credentials if agent.permissions else [])
        if credential_id not in allowed:
            # Decided before the store is read, so a refusal says nothing about
            # whether the store holds this ID.
            raise CredentialAccessError(
                "credential_not_allowed",
                f"Credential not allowed for agent: {credential_id}",
                credential_id=credential_id,
            )
        async with self.session_factory() as session:
            result = await session.execute(
                select(CredentialRow).where(
                    CredentialRow.user_email == user_email,
                    CredentialRow.credential_id == credential_id,
                )
            )
            row = result.scalar_one_or_none()
            if row is None:
                raise CredentialAccessError(
                    "credential_not_found",
                    f"Credential not found: {credential_id}",
                    credential_id=credential_id,
                )
            if row.kind in USER_ONLY_CREDENTIAL_KINDS:
                # Whatever the grant says: no agent, tool, skill program or MCP binding reads it.
                raise CredentialAccessError(
                    "credential_not_allowed",
                    f"Credential not allowed for agent: {credential_id}",
                    credential_id=credential_id,
                )
            refusal = credential_use_error(
                row,
                credential_id=credential_id,
                agent_id=agent.agent_id,
                allowed_credentials=allowed,
            )
            if refusal is not None:
                raise refusal
            return credential_id, field, row

    async def _row_value(
        self,
        row: CredentialRow,
        field: str | None,
        *,
        user_email: str,
        agent_id: str | None,
        record_use: bool,
        confirm: SourceConfirmation | None,
    ) -> CredentialResolution:
        """Read ``field`` of an authorized row.

        No database session is open here: the source of a linked row can wait on the network.
        """

        if row.source == BUILTIN_SOURCE:
            return self._resolution(
                row.credential_id,
                field,
                row.kind,
                self._decrypt_payload(row.encrypted_payload),
                row.version,
                row.row_id,
            )
        read = await self._resolve_linked(
            source=row.source,
            external_ref=row.external_ref,
            credential_id=row.credential_id,
            field=field,
            agent_id=agent_id,
            user_email=user_email,
            log_level=logging.INFO if record_use else logging.DEBUG,
            confirm=confirm,
            known_revision=_aware(row.last_verified_at),
        )
        resolution = CredentialResolution(
            credential_id=row.credential_id,
            field=field,
            value=read.value,
            version=row.version,
            instance_id=row.row_id,
            linked_source=row.source,
            linked_ref=validate_external_ref(row.source, row.external_ref),
            linked_websites=read.websites,
        )
        if record_use:
            self.record_use(resolution, user_email=user_email)
        return resolution

    async def resolve_auth_challenge_response(
        self, notification_id: str, *, user_email: str
    ) -> CredentialResolution:
        """Resolve the answer the responder stored for one auth challenge.

        The only resolution outside an agent's allowlist: it reads the
        responder's own store, and only the row the challenge resolution wrote.
        """

        credential_id = f"challenge_{notification_id}"
        async with self.session_factory() as session:
            row = (
                await session.execute(
                    select(CredentialRow).where(
                        CredentialRow.user_email == user_email,
                        CredentialRow.credential_id == credential_id,
                    )
                )
            ).scalar_one_or_none()
            metadata = (row.metadata_json or {}) if row is not None else {}
            if (
                row is None
                or metadata.get("ephemeral") is not True
                or metadata.get("notification_id") != notification_id
            ):
                raise CredentialAccessError(
                    "auth_challenge_missing_response",
                    "Authentication challenge did not provide the requested response.",
                )
            refusal = credential_use_error(
                row,
                credential_id=credential_id,
                agent_id=str(row.agent_id or ""),
                allowed_credentials=(credential_id,),
            )
            if refusal is not None:
                raise refusal
            kind = row.kind
            version = row.version
            instance_id = row.row_id
            payload = self._decrypt_payload(row.encrypted_payload)
        return self._resolution(credential_id, "value", kind, payload, version, instance_id)

    @staticmethod
    def _resolution(
        credential_id: str,
        field: str | None,
        kind: str,
        payload: dict[str, Any],
        version: int,
        instance_id: str,
    ) -> CredentialResolution:
        if kind == "totp_seed" and field == "otp":
            resolved_value: Any = generate_totp(payload)
        else:
            resolved_value = payload if field is None else payload.get(field)
        if (
            field is not None
            and field not in payload
            and not (kind == "totp_seed" and field == "otp")
        ):
            raise CredentialAccessError(
                "credential_field_not_found",
                f"Credential field not found: {credential_id}.{field}",
                credential_id=credential_id,
                field=field,
            )
        return CredentialResolution(
            credential_id=credential_id,
            field=field,
            value=resolved_value,
            version=version,
            instance_id=instance_id,
        )

    async def _resolve_linked(
        self,
        *,
        source: str,
        external_ref: Mapping[str, Any] | None,
        credential_id: str,
        field: str | None,
        agent_id: str | None,
        user_email: str,
        log_level: int,
        confirm: SourceConfirmation | None,
        known_revision: datetime | None,
    ) -> ExternalValue:
        if field is None:
            raise CredentialAccessError(
                "credential_field_required",
                f"A field is required for a linked credential: {credential_id}",
                credential_id=credential_id,
                hint=f"Reference a field, for example $credential:{credential_id}.password",
            )
        started = time.perf_counter()
        outcome = "internal_error"
        connection_id: str | None = None
        read: ExternalValue | None = None
        code: str | None = None
        reason: str | None = None
        try:
            try:
                handler = self.external_sources.get(source)
                if handler is None:
                    code = "credential_source_unavailable"
                else:
                    ref = validate_external_ref(source, external_ref)
                    connection_id = ref["connection_id"]
                    read = await handler.resolve(
                        ref,
                        field,
                        user_email=user_email,
                        confirm=confirm,
                        known_revision=known_revision,
                    )
            except VaultwardenItemNotFoundError:
                code = "credential_source_item_missing"
            except VaultwardenFieldNotFoundError:
                code = "credential_field_not_found"
            except VaultwardenFieldNotPermittedError:
                code = "credential_field_not_allowed"
            except VaultwardenError as exc:
                code = "credential_source_unavailable"
                reason = vault_error_code(exc)
            except UnknownExternalConnectionError:
                code = "credential_source_unavailable"
                reason = "connection_missing"
            except ExternalSourceStaleError:
                code = "credential_source_stale"
            except ValueError:
                code = "credential_source_unavailable"
            except asyncio.CancelledError:
                outcome = "cancelled"
                raise
            outcome = "ok" if code is None else code
        finally:
            elapsed = time.perf_counter() - started
            LINKED_RESOLUTIONS.labels(source=source, outcome=outcome).inc()
            LINKED_RESOLVE_DURATION.labels(source=source).observe(elapsed)
            logger.log(
                log_level,
                "credential: linked credential resolved",
                extra={
                    "extra_data": {
                        "credential_id": credential_id,
                        "source": source,
                        "connection_id": connection_id,
                        "agent_id": agent_id,
                        "user_email": user_email,
                        "field": field,
                        "outcome": outcome,
                        "reason": reason,
                        "latency_ms": round(elapsed * 1000, 1),
                    }
                },
            )
        # Raised outside the except blocks so the chain holds no client exception.
        if code is not None:
            raise CredentialAccessError(
                code,
                f"{_LINKED_ERROR_MESSAGES[code]}: {credential_id}",
                credential_id=credential_id,
                field=field if code.startswith("credential_field_") else None,
                reason=reason,
            )
        if read is None:
            raise CredentialAccessError(
                "credential_source_unavailable",
                f"{_LINKED_ERROR_MESSAGES['credential_source_unavailable']}: {credential_id}",
                credential_id=credential_id,
            )
        return read

    async def health(self) -> ProviderHealth:
        """Built-in credentials always work, so an external source only degrades the status.

        Health is served without authentication and spans every user's connections, so it
        carries counts per state only: no connection ID or error code. Each owner sees their
        own connections' state through the credential-store API.
        """

        details: dict[str, Any] = {}
        degraded = False
        for source_name, source in sorted(self.external_sources.items()):
            connections = source.health()
            degraded = degraded or any(
                connection.state in ("unlocking", "stale", "error") for connection in connections
            )
            details[source_name] = dict(
                sorted(collections.Counter(connection.state for connection in connections).items())
            )
        return ProviderHealth(
            name="credentials",
            status="degraded" if degraded else "healthy",
            error="An external credential source is locked or stale" if degraded else None,
            details=details or None,
        )

    def _row_to_record(
        self, row: CredentialRow, *, field_names: list[str] | None = None
    ) -> CredentialRecord:
        return CredentialRecord(
            credential_id=row.credential_id,
            user_email=row.user_email,
            scope=row.scope,
            agent_id=row.agent_id,
            kind=row.kind,
            label=row.label,
            description=row.description,
            metadata=row.metadata_json or {},
            source=row.source,
            connection_id=_linked_connection_id(row),
            field_names=list(field_names or []),
            instance_id=row.row_id,
            version=row.version,
            status=row.status,
            created_at=row.created_at,
            updated_at=row.updated_at,
            last_verified_at=row.last_verified_at,
            expires_at=row.expires_at,
            revoked_at=row.revoked_at,
        )
