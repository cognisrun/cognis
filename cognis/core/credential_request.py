"""What ``request_credential`` decides before anybody is asked for a value.

``store`` names where the value goes: the credential store by default, or the secrets. A vault
will be one more destination.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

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
from cognis.models.agent import AgentDefinition
from cognis.models.credential import AUTH_CHALLENGE_CREDENTIAL_PREFIX
from cognis.providers.base import CredentialsProvider
from cognis.store.models import Agent, Secret

SECRET_STORE = "secrets"
# The kind of a request for a secret. No credential has it, so a controller that does not know
# about secrets yet (during a rollout or after a rollback) refuses the answer and stores nothing.
SECRET_KIND = "secret"
# The only field of the form for a secret.
SECRET_FIELD = "secret"
_CREDENTIAL_ONLY_ARGUMENTS = ("link", "kind", "metadata", "required_fields")
_SECRET_SCOPES = ("user", "agent")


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
    knows is a request for a new value of that credential, never a duplicate.
    """

    if arguments.get("allow_similar") is True:
        return
    credential_id = str(arguments["credential_id"])
    if link is not None:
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
    records = [
        record
        for record in (
            await credentials.list_credentials(user_email)
            if whole_store
            else await credentials.list_credentials_for_agent(user_email, agent)
        )
        if not record.credential_id.startswith(AUTH_CHALLENGE_CREDENTIAL_PREFIX)
    ]
    if any(record.credential_id == credential_id for record in records):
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
