"""Linking an external (Vaultwarden) item as an agent credential, and browsing what is linkable.

``request_credential`` with ``link`` and ``list_credentials(store=...)`` share these rules.
Everything here works on item metadata (name, type, field names, website origins, collections);
no value is read or returned.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.credential_grants import grant_credential_to_agent
from cognis.core.credential_search import credential_matches_site
from cognis.models.credential import (
    CredentialAccessError,
    CredentialGrantError,
    CredentialRecord,
    is_canonical_credential_id,
)
from cognis.providers.base import CredentialsProvider
from cognis.providers.credentials.external import (
    LINKED_KIND_BY_ITEM_TYPE,
    VAULTWARDEN_SOURCE,
    ExternalItem,
)
from cognis.store import credential_store_locks
from cognis.store.credential_store_operators import operator_mode
from cognis.store.models import AuditLog

# A large vault must not flood the model's context; the query narrows it.
MAX_LISTED_ITEMS = 200

# The ``store`` of ``list_credentials`` that means the credentials Cognis itself keeps.
COGNIS_STORE = "cognis"

_LIST_ERROR_MESSAGES = {
    "source_unavailable": "The Vaultwarden connection is not available. Try again later.",
    "source_stale": "The Vaultwarden snapshot could not be re-verified. Try again later.",
}


class CredentialLinkError(Exception):
    """The requested link cannot be offered to the user; ``code`` is safe to show the model."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class CredentialLinkRequest:
    """A checked link request: what the approval card shows and what approval links."""

    connection_id: str
    item_id: str
    item_name: str
    item_type: str
    field_names: tuple[str, ...]
    kind: str
    # What the linked row will keep (``link_metadata``); the card shows the item instead.
    metadata: dict[str, str]

    def payload(self) -> dict[str, Any]:
        """The ``link`` object of the notification payload (display data, never a value)."""

        return {
            "connection_id": self.connection_id,
            "item_id": self.item_id,
            "item_name": self.item_name,
            "item_type": self.item_type,
            "field_names": list(self.field_names),
        }


def link_metadata(item: ExternalItem) -> dict[str, str]:
    """The only metadata a linked row keeps, from the first website of the item.

    ``uri_origins`` holds ``scheme://host[:port]`` or, for a stored bare host, ``host[:port]``.
    The first one always decides: a scheme origin gives ``origin`` and ``domain``, a bare host
    only ``domain`` (no scheme is invented).
    """

    if not item.uri_origins:
        return {}
    first = item.uri_origins[0]
    has_scheme = "://" in first
    host = urlsplit(first if has_scheme else f"//{first}").hostname
    if not host:
        return {}
    return {"origin": first, "domain": host} if has_scheme else {"domain": host}


def request_argument_errors(arguments: dict[str, Any]) -> list[str]:
    """Rules of ``request_credential`` arguments that the JSON schema cannot express.

    ``kind`` and ``label`` are optional in the schema only because a link derives them. A link
    always binds the grant to the requesting agent as a user credential, so it takes neither
    ``scope`` nor ``agent_id``, and its ID must be the same string for insert and grant.
    """

    if "link" not in arguments:
        return [
            f"<root>: {name!r} is a required property"
            for name in ("kind", "label")
            if name not in arguments
        ]
    errors = [
        f"<root>: {name!r} is not allowed together with 'link'"
        for name in ("scope", "agent_id")
        if name in arguments
    ]
    if not is_canonical_credential_id(arguments.get("credential_id")):
        errors.append(
            "credential_id: must not be empty, contain '.', or have leading or trailing "
            "whitespace or control characters"
        )
    return errors


async def plan_credential_link(
    credentials: CredentialsProvider, *, user_email: str, arguments: dict[str, Any]
) -> CredentialLinkRequest:
    """Check a ``request_credential`` call that carries ``link``.

    Raises ``CredentialLinkError`` when the connection is unknown or not the user's, the item
    is not in the source snapshot, or ``kind`` conflicts with the item type.
    """

    link = arguments["link"]
    try:
        item: ExternalItem = await credentials.describe_external_item(
            user_email,
            {"connection_id": link["connection_id"], "item_id": link["item_id"]},
        )
    except CredentialAccessError as exc:
        raise CredentialLinkError(exc.code, exc.message) from None
    kind = LINKED_KIND_BY_ITEM_TYPE.get(item.item_type)
    if kind is None:
        raise CredentialLinkError(
            "credential_link_unsupported_item", "This item type cannot be linked"
        )
    requested_kind = arguments.get("kind")
    if requested_kind is not None and requested_kind != kind:
        raise CredentialLinkError(
            "credential_link_kind_conflict",
            f"A {item.item_type} item is linked as kind '{kind}'; omit kind or use '{kind}'",
        )
    return CredentialLinkRequest(
        connection_id=item.connection_id,
        item_id=item.item_id,
        item_name=item.name,
        item_type=item.item_type,
        field_names=item.field_names,
        kind=kind,
        metadata=link_metadata(item),
    )


async def prepare_link(
    credentials_provider: Any, *, requested: dict[str, Any], user_email: str
) -> Any:
    """Validate a link request and build its row outside any transaction.

    ``requested`` is the ``credential_request`` payload an approval would carry. The link holds
    no value. The item is read from the source snapshot (no database session) so a deleted or
    foreign item is refused and the first website comes from the source rather than from the
    request. Shared by the owner's approval and an operator's immediate link.
    """

    credential_id = requested.get("credential_id")
    if not isinstance(credential_id, str) or not is_canonical_credential_id(credential_id):
        raise ValueError(
            "Credential ID must not be empty, contain '.', or have leading or trailing "
            "whitespace or control characters"
        )
    link = requested["link"]
    if not isinstance(link, dict):
        raise ValueError("Credential link must be an object")
    external_ref = {"connection_id": link.get("connection_id"), "item_id": link.get("item_id")}
    try:
        await credentials_provider.require_store_connection(
            user_email, str(external_ref["connection_id"])
        )
        item = await credentials_provider.describe_external_item(user_email, external_ref)
        return credentials_provider.prepare_external_link(
            credential_id=credential_id,
            user_email=user_email,
            source=VAULTWARDEN_SOURCE,
            external_ref=external_ref,
            kind=str(requested.get("kind") or ""),
            label=str(requested.get("label") or ""),
            description=(
                requested["description"] if isinstance(requested.get("description"), str) else None
            ),
            metadata=link_metadata(item) or None,
        )
    except CredentialAccessError as exc:
        raise ValueError(exc.message) from exc


@dataclass(frozen=True)
class OperatorLink:
    """The link an operator got without approval (no value, same fields as an approval)."""

    credential_id: str
    label: str
    kind: str


async def link_as_operator(
    session_factory: async_sessionmaker[AsyncSession],
    credentials: CredentialsProvider,
    *,
    user_email: str,
    agent_id: str,
    requested: dict[str, Any],
) -> OperatorLink | None:
    """Link the requested item for an operator agent and grant it, in one transaction.

    ``requested`` is the payload an approval would carry (see ``prepare_link``). Returns ``None``
    when the agent is not an operator of the connection, so the caller asks for approval: this
    is decided again inside the transaction after the connection row is locked, because the
    owner may have removed the operator since the request was planned. Lock order: connection,
    credential, then the agent. An identical active link succeeds again, as in an approval.
    """

    connection_id = str(requested["link"]["connection_id"])
    async with session_factory() as session:
        if (
            await operator_mode(
                session, user_email=user_email, connection_id=connection_id, agent_id=agent_id
            )
            is None
        ):
            return None
    try:
        prepared = await prepare_link(credentials, requested=requested, user_email=user_email)
    except ValueError as exc:
        raise CredentialLinkError("credential_link_failed", str(exc)) from None
    async with session_factory() as session, session.begin():
        if not await credential_store_locks.lock_connection(
            session, user_email=user_email, connection_id=connection_id
        ):
            return None
        if (
            await operator_mode(
                session, user_email=user_email, connection_id=connection_id, agent_id=agent_id
            )
            is None
        ):
            return None
        try:
            stored = await credentials.link_prepared_credential(session, prepared)
            await grant_credential_to_agent(
                session,
                agent_id=agent_id,
                credential_id=stored.credential_id,
                owner_email=user_email,
            )
        except CredentialAccessError as exc:
            raise CredentialLinkError(exc.code, exc.message) from None
        except CredentialGrantError as exc:
            raise CredentialLinkError("credential_grant_failed", str(exc)) from None
        session.add(
            AuditLog(
                log_id=f"audit_{uuid.uuid4().hex[:12]}",
                event_type="credential_link_operator",
                user_email=user_email,
                agent_id=agent_id,
                details={
                    "connection_id": connection_id,
                    "credential_id": stored.credential_id,
                    "outcome": "linked",
                },
            )
        )
        return OperatorLink(stored.credential_id, stored.label, stored.kind)


async def link_for_owner(
    session_factory: async_sessionmaker[AsyncSession],
    credentials: CredentialsProvider,
    *,
    user_email: str,
    connection_id: str,
    item_id: str,
) -> CredentialRecord:
    """The credential that stands for a vault item the owner picked, created when there is none.

    The owner acts themselves, so there is nothing to approve and no agent gets a grant. The ID
    is derived from the item, so a repeated or concurrent request finds the same credential.
    """

    plan = await plan_credential_link(
        credentials,
        user_email=user_email,
        arguments={"link": {"connection_id": connection_id, "item_id": item_id}},
    )
    existing = await credentials.external_link(
        user_email, connection_id=plan.connection_id, item_id=plan.item_id
    )
    if existing is not None and existing.reusable:
        credential_id = existing.credential_id
    else:
        credential_id = _linked_credential_id(plan)
        if await credentials.credential_exists(credential_id, user_email):
            # A revoked link, or one made for a single agent, holds that ID and stays as it is.
            credential_id = f"{credential_id}-{uuid.uuid4().hex[:6]}"
        try:
            prepared = await prepare_link(
                credentials,
                requested={
                    "credential_id": credential_id,
                    "kind": plan.kind,
                    "label": plan.item_name,
                    "link": plan.payload(),
                },
                user_email=user_email,
            )
            async with session_factory() as session, session.begin():
                await credential_store_locks.lock_connection(
                    session, user_email=user_email, connection_id=plan.connection_id
                )
                await credentials.link_prepared_credential(session, prepared)
        except CredentialAccessError as exc:
            raise CredentialLinkError(exc.code, exc.message) from None
        except ValueError as exc:
            raise CredentialLinkError("credential_link_failed", str(exc)) from None
    record: CredentialRecord | None = await credentials.get_credential(credential_id, user_email)
    if record is None:
        raise CredentialLinkError("credential_link_failed", "The credential was deleted meanwhile")
    return record


def _linked_credential_id(plan: CredentialLinkRequest) -> str:
    """A readable ID that is the same for every request for one item."""

    ascii_name = unicodedata.normalize("NFKD", plan.item_name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:40].strip("-")
    locator = f"{plan.connection_id}\0{plan.item_id}".encode()
    return f"{slug or 'vault-item'}-{hashlib.sha256(locator).hexdigest()[:8]}"


def _item_matches_site(item: ExternalItem, site: str) -> bool:
    return any(credential_matches_site({"domain": origin}, site) for origin in item.uri_origins)


async def list_store_items(
    credentials: CredentialsProvider,
    *,
    user_email: str,
    agent_id: str,
    arguments: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Build the ``list_credentials(store=...)`` result for a vault and whether it is an error.

    Any agent of the user may read item metadata (names, types, field names, website origins,
    collections), never a value. ``arguments`` holds ``store`` and the optional ``collection``
    (ID or name), ``query`` (substring of the item name) and ``domain`` (a site of the item).
    """

    try:
        store = await credentials.resolve_store(user_email, str(arguments["store"]))
    except CredentialAccessError as exc:
        return {"items": [], "error": exc.code, "message": exc.message}, True
    query = arguments.get("query")
    listing = await credentials.list_external_items(
        user_email,
        query=query if isinstance(query, str) else None,
        connection_id=store.connection_id,
    )
    if listing.state == "no_vault_connection":
        # The connection went away after it was resolved: the store is gone for this call.
        return {
            "items": [],
            "error": "store_not_found",
            "message": "No such credential store",
        }, True
    if listing.state != "ok":
        return {
            "items": [],
            "error": listing.state,
            "message": _LIST_ERROR_MESSAGES.get(listing.state, "Vaultwarden is not available."),
        }, True
    names = {collection.collection_id: collection.name for collection in listing.collections}
    wanted = arguments.get("collection")
    wanted_ids: set[str] | None = None
    if isinstance(wanted, str) and wanted.strip():
        needle = wanted.strip().casefold()
        wanted_ids = {
            collection_id
            for collection_id, name in names.items()
            if collection_id == wanted.strip() or name.casefold() == needle
        }
        # A collection whose name could not be read still matches by its ID.
        wanted_ids.add(wanted.strip())
    mode = (await credentials.operator_modes(user_email, agent_id)).get(store.connection_id)
    domain = arguments.get("domain")
    matching = [
        (item, link)
        for item, link in listing.items
        if (wanted_ids is None or wanted_ids.intersection(item.collection_ids))
        and (not domain or _item_matches_site(item, str(domain)))
    ]
    entries: list[dict[str, Any]] = []
    for item, link in matching[:MAX_LISTED_ITEMS]:
        entry: dict[str, Any] = {
            "connection_id": item.connection_id,
            "item_id": item.item_id,
            "name": item.name,
            "type": item.item_type,
            "field_names": list(item.field_names),
            "uri_origins": list(item.uri_origins),
            "collections": [
                {"id": collection_id, "name": names.get(collection_id)}
                for collection_id in item.collection_ids
            ],
        }
        if link is not None and link.reusable:
            entry["linked_credential_id"] = link.credential_id
        elif link is not None:
            # A revoked or differently scoped link: its ID cannot be requested again.
            entry["linked_credential_state"] = "unavailable"
        if mode is not None:
            entry["operator_mode"] = mode
        entries.append(entry)
    result: dict[str, Any] = {
        "store": {"connection_id": store.connection_id, "name": store.name},
        "items": entries,
        "collections": [
            {"id": collection_id, "name": name} for collection_id, name in names.items()
        ],
    }
    if len(matching) > MAX_LISTED_ITEMS:
        result["truncated"] = True
        result["total"] = len(matching)
        result["hint"] = "Narrow the list with 'query' or 'collection'."
    return result, False
