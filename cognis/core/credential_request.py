"""What ``request_credential`` decides before anybody is asked for a value.

``store`` names where the value goes: the credential store by default, the secrets, or one of the
user's vaults (``credential_vault_request``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.credential_link import CredentialLinkRequest
from cognis.core.credential_management import (
    CredentialManagementError,
    ManagedStore,
    oauth_secret_names,
    require_changeable_secret,
)
from cognis.core.credential_search import SimilarValue, similar_credentials, similar_secrets
from cognis.login_binding import LoginBinding, UnreadableSiteError, login_bindings
from cognis.models.agent import AgentDefinition
from cognis.providers.base import CredentialsProvider
from cognis.store.models import Agent, CredentialRow, Secret

CREDENTIAL_STORE = "credentials"
SECRET_STORE = "secrets"
# The kind of a request for a secret. No credential has it, so a controller that does not know
# about secrets yet (during a rollout or after a rollback) refuses the answer and stores nothing.
SECRET_KIND = "secret"
# The only field of the form for a secret.
SECRET_FIELD = "secret"
_CREDENTIAL_ONLY_ARGUMENTS = ("link", "kind", "metadata", "required_fields")
_SECRET_SCOPES = ("user", "agent")
# What a host is made of. One with anything else in it is no site, only text.
_HOST = re.compile(r"[a-z0-9_.:-]+")
_DEFAULT_PORTS = {"https": 443, "http": 80}


class CredentialRequestSite(BaseModel):
    """The site a requested value will be bound to, as the card shows it to the person.

    The agent chose the site, so the text is made from the binding and is plain ASCII. The stored
    site is for the person alone: it never goes into the payload, which agents can read.
    """

    #: A domain stands for its subdomains too, an origin only for itself.
    sites: list[str] = Field(default_factory=list)
    #: The sites of the stored credential, when the new value changes them. Both lists can be
    #: empty: a credential without a site gets one, or one with a site loses it.
    previous: list[str] | None = None


def bound_sites(metadata: Any) -> list[str]:
    """The sites that a credential with ``metadata`` is bound to, in their real form.

    None too for one that names only sites nobody can read: its value goes nowhere.
    """

    if not isinstance(metadata, Mapping):
        return []
    try:
        bindings = login_bindings(metadata)
    except UnreadableSiteError:
        return []
    texts = (_site_text(binding) for binding in bindings)
    return list(dict.fromkeys(text for text in texts if text is not None))


def _site_text(binding: LoginBinding) -> str | None:
    if "domain" in binding:
        return _host_text(binding["domain"])
    try:
        origin = urlsplit(binding["origin"])
        port = origin.port
    except ValueError:
        return None
    host = _host_text(origin.hostname or "")
    if host is None or origin.scheme not in _DEFAULT_PORTS:
        return None
    if ":" in host:
        host = f"[{host}]"
    if port is not None and port != _DEFAULT_PORTS[origin.scheme]:
        host = f"{host}:{port}"
    return f"{origin.scheme}://{host}"


def _host_text(host: str) -> str | None:
    """``host`` in ASCII, with letters of other alphabets as punycode.

    Nothing is translated into similar letters first, as browsers do. A binding is compared as it
    is, so a host that only a browser would take for another one has to look different here.
    """

    host = ".".join(
        label if label.isascii() else f"xn--{label.encode('punycode').decode('ascii')}"
        for label in host.split(".")
    )
    return host if _HOST.fullmatch(host) else None


async def credential_request_sites(
    session: AsyncSession, owner_email: str, requests: Mapping[str, Mapping[str, Any]]
) -> dict[str, CredentialRequestSite]:
    """What the cards of ``requests`` (payloads by notification ID) say about the site.

    Only for the answer to the person who decides. A request that neither names a site nor takes
    one away has no entry. A link and a value for a vault have the sites of the vault item,
    which their cards show, and a secret has none.
    """

    typed = {
        notification_id: payload
        for notification_id, payload in requests.items()
        if "link" not in payload
        and "vault" not in payload
        and payload.get("kind") != SECRET_KIND
        and isinstance(payload.get("credential_id"), str)
    }
    if not typed:
        return {}
    stored = {
        credential_id: bound_sites(metadata)
        for credential_id, metadata in await session.execute(
            select(CredentialRow.credential_id, CredentialRow.metadata_json).where(
                CredentialRow.user_email == owner_email,
                CredentialRow.credential_id.in_({p["credential_id"] for p in typed.values()}),
            )
        )
    }
    shown: dict[str, CredentialRequestSite] = {}
    for notification_id, payload in typed.items():
        # The value replaces the whole metadata, so a request without a site takes it away.
        sites = bound_sites(payload.get("metadata"))
        previous = stored.get(payload["credential_id"])
        if sites or previous:
            shown[notification_id] = CredentialRequestSite(
                sites=sites, previous=previous if previous != sites else None
            )
    return shown


def vault_store(arguments: Mapping[str, Any]) -> str | None:
    """The vault a call names as ``store``; ``None`` for the stores of Cognis itself."""

    store = arguments.get("store")
    return None if store in {None, CREDENTIAL_STORE, SECRET_STORE} else str(store)


def secret_argument_errors(arguments: Mapping[str, Any]) -> list[str]:
    """Rules of a call with ``store='secrets'`` that the JSON schema cannot express."""

    errors = [
        f"<root>: {name!r} is not allowed together with store 'secrets'"
        for name in _CREDENTIAL_ONLY_ARGUMENTS
        if name in arguments
    ]
    if not str(arguments.get("credential_id") or "").strip():
        errors.append("credential_id: must name the secret")
    scope = arguments.get("scope", "user")
    if scope not in _SECRET_SCOPES:
        errors.append("scope: must be 'user' or 'agent' for a secret")
    if (scope == "agent") != ("agent_id" in arguments):
        errors.append("agent_id: required for scope 'agent' and not allowed otherwise")
    return errors


async def check_new_credential(
    credentials: CredentialsProvider,
    *,
    user_email: str,
    agent: AgentDefinition,
    whole_store: bool,
    arguments: Mapping[str, Any],
    link: CredentialLinkRequest | None,
) -> None:
    """Refuse a new credential that looks like one the agent already knows.

    An agent that does not manage the whole store learns only about credentials it is granted,
    and about a vault item that is linked already, which the vault listing also shows. An ID it
    knows is a request for a new value of that credential, never a duplicate; only a new vault
    item cannot take the ID of a credential Cognis keeps itself.
    """

    allow_similar = arguments.get("allow_similar") is True
    credential_id = str(arguments["credential_id"])
    if link is not None and not allow_similar:
        linked = await credentials.external_link(
            user_email, connection_id=link.connection_id, item_id=link.item_id
        )
        if linked is not None and linked.reusable and linked.credential_id != credential_id:
            raise _similar_error(
                "credential",
                [
                    {
                        "credential_id": linked.credential_id,
                        "reason": "linked to the same vault item",
                    }
                ],
                "credential_id",
            )
    records = (
        await credentials.list_credentials(user_email)
        if whole_store
        else await credentials.list_credentials_for_agent(user_email, agent)
    )
    if any(record.credential_id == credential_id for record in records):
        if vault_store(arguments) is None:
            return
        raise CredentialManagementError(
            "credential_already_exists",
            "Cognis itself keeps the credential with this credential_id. Choose another one for "
            "the vault item, or omit store to replace the value.",
        )
    if allow_similar:
        return
    similar = similar_credentials(
        records,
        credential_id=credential_id,
        kind=link.kind if link is not None else str(arguments["kind"]),
        label=str(arguments.get("label") or (link.item_name if link is not None else "")),
        metadata=link.metadata if link is not None else arguments.get("metadata"),
    )
    if similar:
        raise _similar_error(
            "credential", [describe_similar(match) for match in similar], "credential_id"
        )


def describe_similar(match: SimilarValue) -> dict[str, Any]:
    """A similar credential as a tool result shows it."""

    return {
        "credential_id": match.record.credential_id,
        "kind": match.record.kind,
        "label": match.record.label,
        "status": match.record.status,
        "reason": match.reason,
    }


async def plan_secret_request(
    session_factory: async_sessionmaker[AsyncSession],
    store: ManagedStore,
    arguments: Mapping[str, Any],
) -> dict[str, Any]:
    """Check a request for a secret and return the payload its form is made of."""

    name = str(arguments["credential_id"]).strip()
    scope = str(arguments.get("scope", "user"))
    agent_id = arguments.get("agent_id")
    async with session_factory() as session:
        if agent_id is not None:
            owner = await session.scalar(
                select(Agent.owner_email).where(Agent.agent_id == agent_id)
            )
            if owner != store.owner_email:
                raise CredentialManagementError(
                    "agent_not_found", f"Agent {agent_id} is not an agent of this user."
                )
        require_changeable_secret(
            store.owner_email, name, scope, await oauth_secret_names(session, store.owner_email)
        )
        rows = (
            await session.execute(
                select(Secret.name, Secret.scope, Secret.agent_id, Secret.description).where(
                    Secret.user_email == store.owner_email
                )
            )
        ).mappings()
        records = [dict(row) for row in rows]
    current = next(
        (
            record
            for record in records
            if (record["name"], record["scope"], record["agent_id"]) == (name, scope, agent_id)
        ),
        None,
    )
    if current is None and arguments.get("allow_similar") is not True:
        similar = similar_secrets(records, name=name, scope=scope, agent_id=agent_id)
        if similar:
            raise _similar_error(
                "secret",
                [
                    {key: match.record[key] for key in ("name", "scope", "agent_id")}
                    for match in similar
                ],
                "name",
            )
    description = arguments.get("description")
    return {
        "credential_id": name,
        "kind": SECRET_KIND,
        "label": arguments.get("label") or name,
        "message": description or f"Cognis stores this value as the secret {name}.",
        "description": description or (current or {}).get("description"),
        "scope": scope,
        "agent_id": agent_id,
        "metadata": {},
        "required_fields": [SECRET_FIELD],
    }


def _similar_error(what: str, similar: list[dict[str, Any]], key: str) -> CredentialManagementError:
    return CredentialManagementError(
        f"similar_{what}_exists",
        f"A similar {what} already exists, so nobody was asked. Use it, or pass its {key} as "
        "credential_id to replace its value. If the user needs both, repeat the call with "
        "allow_similar=true.",
        similar=similar,
        credential_stored=False,
    )
