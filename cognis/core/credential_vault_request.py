"""``request_credential`` for a value that belongs in the user's vault.

A person types the value into the request form. Cognis writes it to the vault and keeps only the
link, so an agent neither sees nor passes it. A new credential becomes a new vault item; a new
value of a linked credential goes into the item it stands for.

The vault is written before the database, because no transaction spans both. A repeated answer to
the same request finds what the first one wrote, so a failure in between costs nothing but the
repetition.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.credential_grants import grant_credential_to_agent
from cognis.core.credential_link import item_matches_site, link_metadata
from cognis.core.credential_management import CredentialManagementError
from cognis.login_binding import UnreadableSiteError, describe_sites, login_bindings, url_origin
from cognis.models.credential import CredentialAccessError, is_canonical_credential_id
from cognis.providers.base import CredentialsProvider
from cognis.providers.credentials.external import (
    LINKED_KIND_BY_ITEM_TYPE,
    VAULTWARDEN_SOURCE,
    ExternalItem,
    ExternalStore,
    LinkedItem,
)
from cognis.providers.credentials.vaultwarden import VaultwardenNewItem

# The kind of a request whose value goes to a vault. No credential has it, so a controller that
# does not know about vault writes (during a rollout or after a rollback) refuses the answer.
VAULT_ITEM_KIND = "vault_item"

# What a new item is made of: its type, and the item field each form field fills.
_NEW_ITEMS: dict[str, tuple[str, dict[str, str]]] = {
    "username_password": ("login", {"username": "username", "password": "password"}),
    "token": ("login", {"token": "password"}),
    "text": ("secure_note", {"text": "notes"}),
}
_LOGIN_FIELDS = ("username", "password")
_SITE_KEYS = ("login_url", "origin", "domain")
_CUSTOM_FIELD_PREFIX = "fields."


def vault_argument_errors(arguments: Mapping[str, Any]) -> list[str]:
    """Rules of a call that names a vault as ``store``, beyond the JSON schema."""

    errors = [
        f"<root>: {name!r} is not allowed when store names a vault"
        for name in ("link", "scope", "agent_id")
        if name in arguments
    ]
    metadata = arguments.get("metadata")
    if isinstance(metadata, dict):
        errors += [
            f"metadata: a vault item keeps only {', '.join(_SITE_KEYS)} (as its website), not {key!r}"
            for key in metadata
            if key not in _SITE_KEYS
        ]
    if not is_canonical_credential_id(arguments.get("credential_id")):
        errors.append(
            "credential_id: must not be empty, contain '.', or have leading or trailing "
            "whitespace or control characters"
        )
    if not str(arguments.get("label") or "").strip():
        errors.append("label: the vault item is named after it")
    return errors


async def plan_vault_request(
    credentials: CredentialsProvider,
    *,
    user_email: str,
    arguments: Mapping[str, Any],
    store: str | None,
    vaults_allowed: bool = True,
) -> dict[str, Any] | None:
    """What the request form carries, or ``None`` when Cognis itself keeps the value.

    ``store`` is the vault the call names, if any; the ID of a linked credential means its vault
    without naming it. A step profile that keeps a turn to the built-in store refuses both
    (``vaults_allowed``). Everything that can be known before a person is asked is checked here
    and refused with a ``CredentialManagementError``.
    """

    credential_id = str(arguments["credential_id"])
    try:
        linked: LinkedItem | None = await credentials.linked_item(credential_id, user_email)
        if not vaults_allowed and (linked is not None or store is not None):
            raise CredentialManagementError(
                "store_not_in_profile",
                "This step profile only allows the default credential store.",
            )
        if linked is not None:
            return await _plan_new_value(credentials, user_email, linked, arguments, store)
        if store is not None:
            return await _plan_new_item(credentials, user_email, arguments, store)
    except CredentialAccessError as exc:
        raise CredentialManagementError(exc.code, exc.message) from None
    return None


async def _plan_new_value(
    credentials: CredentialsProvider,
    user_email: str,
    linked: LinkedItem,
    arguments: Mapping[str, Any],
    store: str | None,
) -> dict[str, Any]:
    connection = await credentials.resolve_store(user_email, linked.external_ref["connection_id"])
    if (
        store is not None
        and (await credentials.resolve_store(user_email, store)).connection_id
        != connection.connection_id
    ):
        raise CredentialManagementError(
            "credential_already_exists",
            f"This credential_id is linked to an item in the vault {connection.name}. Choose "
            "another one, or omit store to change that item.",
        )
    _require_writable(connection)
    item: ExternalItem = await credentials.describe_external_item(user_email, linked.external_ref)
    if not all(item_matches_site(item, site) for site in _websites(arguments.get("metadata"))):
        raise CredentialManagementError(
            "vault_item_website_differs",
            "The vault item belongs to another website. Only the user can change that, in the "
            "vault itself. Repeat the call without the website to change the value.",
        )
    changeable = [
        *(_LOGIN_FIELDS if item.item_type == "login" else ()),
        "notes",
        *(name for name in item.field_names if name.startswith(_CUSTOM_FIELD_PREFIX)),
    ]
    requested = arguments.get("required_fields") or [
        "password" if item.item_type == "login" else "notes"
    ]
    fields = list(dict.fromkeys(str(name) for name in requested))
    unknown = [name for name in fields if name not in changeable]
    if unknown:
        raise CredentialManagementError(
            "vault_item_field_missing",
            f"The vault item has no field {', '.join(unknown)} that can be changed. Name the "
            "fields to change in required_fields.",
            changeable_fields=changeable,
        )
    return _payload(
        arguments,
        label=linked.label,
        fields={name: name for name in fields},
        message=f"Cognis saves the new value to the item {item.name} in the vault {connection.name}.",
        vault={
            "action": "update",
            "connection_id": connection.connection_id,
            "vault": connection.vault,
            "store_name": connection.name,
            "item_id": item.item_id,
            "item_name": item.name,
            "item_type": item.item_type,
            "revision": item.revision.isoformat() if item.revision is not None else None,
            "browser_use": _browser_use(item.websites),
        },
    )


async def _plan_new_item(
    credentials: CredentialsProvider, user_email: str, arguments: Mapping[str, Any], store: str
) -> dict[str, Any]:
    connection: ExternalStore = await credentials.resolve_store(user_email, store)
    _require_writable(connection)
    shape = _NEW_ITEMS.get(str(arguments["kind"]))
    if shape is None:
        raise CredentialManagementError(
            "vault_kind_not_supported",
            f"A vault item can be created for the kinds {', '.join(_NEW_ITEMS)}.",
        )
    item_type, fields = shape
    name = str(arguments["label"])
    websites = _websites(arguments.get("metadata"))
    if websites and item_type != "login":
        raise CredentialManagementError(
            "vault_website_invalid",
            "A note in a vault keeps no website, so its value could go to any page. Use the kind "
            "token to limit it to the site, or omit the website.",
        )
    if len(websites) > 1:
        raise CredentialManagementError(
            "vault_website_invalid",
            "Name one website for the vault item. The value is entered only there, and the user "
            "can add others in the vault.",
        )
    uri = websites[0] if websites else None
    listing = await credentials.list_external_items(
        user_email, connection_id=connection.connection_id
    )
    if listing.state != "ok":
        raise CredentialManagementError(
            "credential_source_unavailable", "The vault does not answer. Try again later."
        )
    collection = next(
        (
            entry
            for entry in listing.collections
            if entry.collection_id == connection.new_items_collection_id
        ),
        None,
    )
    if connection.new_items_collection_id is not None and (
        collection is None or not collection.writable
    ):
        raise CredentialManagementError(
            "vault_write_refused",
            "The vault does not let its account add items to the collection chosen for new ones. "
            "The owner of the connection can choose another in Settings.",
        )
    if arguments.get("allow_similar") is not True:
        similar = [
            item
            for item, _ in listing.items
            if item.name.casefold() == name.casefold() or (uri and item_matches_site(item, uri))
        ]
        if similar:
            raise CredentialManagementError(
                "similar_vault_item_exists",
                "The vault already has a similar item, so nobody was asked. Use it with link. If "
                "the user needs both, repeat the call with allow_similar=true.",
                similar=[
                    {
                        "connection_id": item.connection_id,
                        "item_id": item.item_id,
                        "name": item.name,
                        "type": item.item_type,
                    }
                    for item in similar[:20]
                ],
                credential_stored=False,
            )
    return _payload(
        arguments,
        label=name,
        fields=fields,
        message=f"Cognis saves this as a new item in the vault {connection.name}.",
        vault={
            "action": "create",
            "connection_id": connection.connection_id,
            "vault": connection.vault,
            "store_name": connection.name,
            "item_name": name,
            "item_type": item_type,
            "collection_id": connection.new_items_collection_id,
            "collection_name": collection.name if collection is not None else None,
            "website": uri,
            "browser_use": _browser_use(websites),
            "requested_at": datetime.now(UTC).isoformat(),
        },
    )


def _require_writable(connection: ExternalStore) -> None:
    if connection.read_only:
        raise CredentialManagementError(
            "vault_read_only",
            f"The connection to the vault {connection.name} is read-only, so nobody was asked. Its "
            "owner can allow changes in Settings, or change the item in the vault itself.",
        )


def _payload(
    arguments: Mapping[str, Any],
    *,
    label: str,
    fields: dict[str, str],
    message: str,
    vault: dict[str, Any],
) -> dict[str, Any]:
    description = arguments.get("description")
    # An agent writes the description, so the last line is Cognis's own, also where the message
    # is all a person gets.
    return {
        "kind": VAULT_ITEM_KIND,
        "label": label,
        "message": f"{description or message}\n\n{vault['browser_use']}",
        "description": description,
        "scope": "user",
        "agent_id": None,
        "metadata": {},
        "required_fields": list(fields),
        # ``fields`` maps each field of the form to the item field it fills.
        "vault": {**vault, "fields": fields},
    }


def _browser_use(websites: Sequence[str]) -> str:
    """Where a browser may enter a value of an item, by the rules that decide it at its use.

    An item without websites counts as unlimited. One of its credentials may remember a site it
    had once, but another one may not.
    """

    try:
        bindings = login_bindings({}, websites)
    except UnreadableSiteError:
        return "Cognis cannot read its website, so the browser enters it on no page."
    if not bindings:
        return "It names no website, so the browser can enter it on any page."
    return f"In the browser, Cognis enters it only on {describe_sites(bindings)}."


def _websites(metadata: Any) -> list[str]:
    """The sites a call names, each as ``scheme://host[:port]``.

    The form shows exactly this and the item keeps it, so a person approves the place the value
    may go to and not an address that only looks like it.
    """

    sites: list[str] = []
    for key in _SITE_KEYS:
        site = metadata.get(key) if isinstance(metadata, dict) else None
        if site is None or (isinstance(site, str) and not site.strip()):
            continue
        address = site.strip() if isinstance(site, str) else ""
        if key == "domain":
            try:
                address = f"https://{address}" if login_bindings({key: address}) else ""
            except UnreadableSiteError:
                address = ""
        origin = url_origin(address)
        if not origin or origin.endswith(":0"):  # No server has port 0.
            raise CredentialManagementError(
                "vault_website_invalid",
                f"metadata.{key} is not a site Cognis can read. Name a domain such as "
                "example.com, or an origin or login_url that starts with https:// or http://.",
            )
        if origin not in sites:
            sites.append(origin)
    return sites


async def resolve_vault_request(
    credentials: Any,
    *,
    requested: Mapping[str, Any],
    request_id: str,
    user_email: str,
    submitted: Mapping[str, Any],
    grant_agent_ids: Sequence[str],
) -> Callable[[AsyncSession], Awaitable[dict[str, Any]]]:
    """Write the submitted values to the vault and return what the database still has to keep.

    Runs under the claim of the request; the returned step belongs in the transaction that
    resolves it. A ``ValueError`` goes back to the person, who can answer again.
    """

    vault = requested["vault"]
    credential_id = str(requested["credential_id"])
    values: dict[str, str] = {}
    for form_field, item_field in vault["fields"].items():
        value = submitted.get(form_field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Credential approval is missing required fields: {form_field}")
        values[item_field] = value
    creates = vault["action"] == "create"
    link: Any = None
    try:
        if creates:
            if await credentials.credential_exists(credential_id, user_email):
                raise ValueError(
                    f"A credential {credential_id} already exists, so nothing was saved."
                )
            item = await credentials.create_external_item(
                user_email,
                VaultwardenNewItem(
                    name=str(vault["item_name"]),
                    item_type=str(vault["item_type"]),
                    fields=values,
                    uri=vault.get("website"),
                ),
                connection_id=str(vault["connection_id"]),
                vault=str(vault["vault"]),
                collection_id=vault.get("collection_id"),
                request_id=request_id,
                requested_at=datetime.fromisoformat(vault["requested_at"]),
            )
            external_ref = {"connection_id": item.connection_id, "item_id": item.item_id}
            link = credentials.prepare_external_link(
                credential_id=credential_id,
                user_email=user_email,
                source=VAULTWARDEN_SOURCE,
                external_ref=external_ref,
                kind=LINKED_KIND_BY_ITEM_TYPE[item.item_type],
                label=str(requested["label"]),
                description=requested.get("description"),
                metadata=link_metadata(item) or None,
            )
        else:
            external_ref = {
                "connection_id": str(vault["connection_id"]),
                "item_id": str(vault["item_id"]),
            }
            linked = await credentials.linked_item(credential_id, user_email)
            if linked is None or linked.external_ref != external_ref:
                raise ValueError(
                    f"Credential {credential_id} no longer stands for this vault item, so "
                    "nothing was saved."
                )
            revision = vault.get("revision")
            item = await credentials.update_external_item(
                user_email,
                external_ref,
                values,
                vault=str(vault["vault"]),
                request_id=request_id,
                expected_revision=datetime.fromisoformat(revision) if revision else None,
            )
    except CredentialAccessError as exc:
        raise ValueError(exc.message) from None

    async def commit(session: AsyncSession) -> dict[str, Any]:
        try:
            await credentials.require_vault_in(
                session, user_email, str(vault["connection_id"]), str(vault["vault"])
            )
            if creates:
                stored = await credentials.link_prepared_credential(session, link)
            else:
                stored = await credentials.renew_linked_credential_in(
                    session, credential_id, user_email, external_ref, revision=item.revision
                )
        except CredentialAccessError as exc:
            raise ValueError(exc.message) from None
        for agent_id in grant_agent_ids:
            await grant_credential_to_agent(
                session,
                agent_id=agent_id,
                credential_id=stored.credential_id,
                owner_email=user_email,
            )
        return {
            "credential_id": stored.credential_id,
            "credential_label": stored.label,
            "credential_kind": stored.kind,
            # What a reference names, for example ``$credential:<id>.password``.
            "credential_fields": list(values),
            "vault_action": "created" if creates else "updated",
        }

    return commit
